"""Intake stage worker: poll the forwarding-target mailbox and feed each
new message to the ingestion core. Dormant until IMAP settings exist (same
pattern as the LLM config — wiring present, activation deliberate).

Chain model: each successful run re-enqueues itself intake_poll_seconds
later. If a run exhausts its retries, the chain STOPS and the failure sits
in the failed registry at /ops/queues — restart with
`python -m scripts.start_intake` after fixing the cause. A silently
immortal poller that swallows errors would be worse than a visible stall.

One transaction per email: a poison message fails alone, the rest of the
batch still lands. Messages are marked \\Seen only after their commit, so a
crash mid-batch re-reads at most the unfinished tail — idempotent thanks to
the Message-ID dedupe."""

import imaplib
import logging
from contextlib import suppress
from datetime import datetime, timedelta, timezone

from app.config import settings
from app.db import SessionLocal
from app.intake import ingest_eml
from app.models import Inquiry

logger = logging.getLogger(__name__)
IMAP_TIMEOUT_SECONDS = 60


class IntakeBatchError(Exception):
    """Some messages in the batch failed; the rest landed."""


def poll_intake() -> str:
    if not settings.imap_host:
        return "imap not configured — poller dormant"

    conn = imaplib.IMAP4_SSL(
        settings.imap_host, settings.imap_port, timeout=IMAP_TIMEOUT_SECONDS
    )
    processed = 0
    failures: list[str] = []
    try:
        conn.login(settings.imap_user, settings.imap_password)
        conn.select(settings.imap_folder)
        _, data = conn.search(None, "UNSEEN")
        for num in (data[0] or b"").split():
            # BODY.PEEK[], not RFC822: a plain RFC822 fetch sets \Seen
            # server-side (RFC 3501 §6.4.5), so a message that failed
            # afterwards was already read and never came back in the
            # UNSEEN set — the mail was lost with no trace. We now set
            # \Seen ourselves, only after both commit and dispatch succeed.
            try:
                _, fetched = conn.fetch(num, "(BODY.PEEK[])")
            except (imaplib.IMAP4.abort, OSError) as exc:
                # Transport dropped: abort the remaining loop rather than
                # generating N identical failures on a dead socket.
                failures.append(f"{num!r}: {type(exc).__name__}: {exc}")
                logger.warning("intake: IMAP transport error on %r: %s", num, exc)
                break
            except Exception as exc:
                failures.append(f"{num!r}: {type(exc).__name__}: {exc}")
                continue
            try:
                if (not fetched or not isinstance(fetched[0], tuple)
                        or len(fetched[0]) < 2
                        or not isinstance(fetched[0][1], (bytes, bytearray))):
                    raise ValueError(f"unexpected IMAP fetch payload: {fetched!r}")
                raw = bytes(fetched[0][1])
                session = SessionLocal()
                try:
                    result = ingest_eml(session, raw)
                    session.commit()
                finally:
                    session.close()
                dispatch(result)
            except Exception as exc:
                # Per-message containment, as the module docstring
                # promises: without it one poison mail aborted the batch,
                # every later message was skipped, the poller chain died
                # after its retries, and the front door stayed shut.
                # Left UNSEEN on purpose so nothing is lost; the failure
                # is re-raised after the batch for the failed registry.
                failures.append(f"{num!r}: {type(exc).__name__}: {exc}")
                continue
            try:
                conn.store(num, "+FLAGS", "\\Seen")
            except (imaplib.IMAP4.abort, OSError) as exc:
                failures.append(f"{num!r}: {type(exc).__name__}: {exc}")
                logger.warning("intake: IMAP store error on %r: %s", num, exc)
                break
            except Exception as exc:
                failures.append(f"{num!r}: {type(exc).__name__}: {exc}")
                continue
            processed += 1
    finally:
        with suppress(Exception):
            conn.logout()

    # re-arm FIRST: the chain must survive a failing message, exactly as
    # the tender poll and the weekly chains do
    _reschedule()
    if failures:
        raise IntakeBatchError(
            f"{processed} message(s) processed, {len(failures)} failed and "
            f"left unread: " + " | ".join(failures))
    return f"processed {processed} message(s)"


def dispatch(result) -> str | None:
    """Enqueue whatever the committed ingest outcome needs next — shared
    by the IMAP poller and the capture route (one front door, one
    hand-off). Returns the stage enqueued, if any."""
    if result.inquiry_id is None:
        # a staff reply (recorded without an inquiry), or its redelivery:
        # nothing downstream acts on it
        return None
    if result.status == "created":
        _enqueue_parsing(result.inquiry_id)
        return "parsing"
    if result.resumed:
        _enqueue_extraction(result.inquiry_id)
        return "extraction"
    if result.status == "attached":
        # a reply on a SENT quote -> one classify call -> a proposal for
        # the human (the job re-checks eligibility)
        _enqueue_classification(result.message_id)
        return "classify"
    if result.status == "duplicate":
        # crash-window recovery: a previous cycle may have died
        # between commit and enqueue — the inquiry exists but no
        # parsing job ever ran. Re-arm it; the state machine makes
        # a double-enqueue fail loudly rather than double-process.
        # (The capture route relies on this too: re-sending the same
        # capture form after a queue outage re-arms, never duplicates.)
        session = SessionLocal()
        try:
            stuck = session.get(Inquiry, result.inquiry_id)
            status = stuck.status if stuck is not None else None
        finally:
            session.close()
        if status == "received":
            _enqueue_parsing(result.inquiry_id)
            return "parsing"
        if status == "extracting":
            # same crash window on the REPLY path: a resumed
            # clarification answer commits the transition to
            # 'extracting' before the enqueue, so a crash in
            # between stored the reply but never re-armed
            # extraction — the customer's answer sat unread
            # and the inquiry hung. A double-enqueue against
            # a legitimately running job fails loudly at the
            # transition (documented behavior), never
            # double-processes.
            _enqueue_extraction(result.inquiry_id)
            return "extraction"
        if status == "sent":
            # same crash window for reply classification; an already-
            # classified reply enqueues nothing
            _enqueue_classification(result.message_id)
            return "classify"
    return None


def _enqueue_parsing(inquiry_id):
    from app.workers.parsing import parse_inquiry
    from app.workers.queue import enqueue
    enqueue("parsing", parse_inquiry, str(inquiry_id))


def _enqueue_extraction(inquiry_id):
    from app.workers.extraction import extract_inquiry
    from app.workers.queue import enqueue
    enqueue("extraction", extract_inquiry, str(inquiry_id))


def _enqueue_classification(message_id_header):
    from app.workers.classify import enqueue_reply_classification
    enqueue_reply_classification(message_id_header)


def _reschedule():
    # Duplicate guard like every other self-arming chain: poll_intake
    # re-arms and THEN raises on batch failures, so RQ's 3 retries re-ran
    # the whole function — each execution arming another poller. One
    # un-ingestable mail turned 1 poller into 4 after one interval, 16
    # after two (4^n), each opening its own IMAP login.
    from app.workers.queue import rearm_if_not_already_armed
    rearm_if_not_already_armed(
        "intake",
        poll_intake,
        datetime.now(timezone.utc)
        + timedelta(seconds=settings.intake_poll_seconds),
    )
