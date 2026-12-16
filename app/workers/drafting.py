"""Drafting-stage jobs: send an APPROVED clarification, and mark unanswered
ones expired after the configured window (visibility only — reminder
cadence is Session 6)."""

import uuid
from datetime import datetime, timedelta, timezone

from app.clarifications import stale_reason, supersede
from app.config import settings
from app.db import session_scope
from app.mailer import (
    ClarificationStale,
    MailerConnectFailed,
    UnresolvedSend,
    send_clarification,
)
from app.models import Clarification, Inquiry

__all__ = ["UnresolvedSend"]  # re-exported: tests and ops tooling catch it here


def _arm_expiry(clarification_id: str, sent_at) -> None:
    """Idempotent: a FIXED job id per clarification (RQ overwrites the
    job hash and ZADDs the same member), and anchored on sent_at so a
    retry never stretches the window."""
    from app.workers.queue import enqueue_at
    enqueue_at("drafting",
               (sent_at or datetime.now(timezone.utc))
               + timedelta(days=settings.clarification_expiry_days),
               expire_clarification_job, clarification_id,
               job_id=f"expire-clarification-{clarification_id}")


def send_clarification_job(clarification_id: str):
    with session_scope() as session:
        clarification = session.get(Clarification,
                                    uuid.UUID(clarification_id))
        if clarification is None:
            # the row is gone (a demo reset or an Art.-17 purge wiped the
            # inquiry after the approval): nothing to send
            return f"clarification {clarification_id}: gone, nothing sent"
        if clarification.status == "sending":
            # SMTP is not transactional: the mail may well have left
            # before the failure that brought us back here. Retrying
            # would ask the customer the same questions twice — this
            # ends in the failed registry for a human instead.
            raise UnresolvedSend(
                f"clarification {clarification_id}: a previous send "
                f"attempt left this row unresolved — check the mailbox "
                f"and set the status by hand")
        if clarification.status == "sent":
            # the retry of a job whose SEND committed but whose expiry
            # arming failed (Redis blip): it used to return here as a
            # silent success, so the clarification stayed 'sent' forever
            # and nothing reached the failed registry. Re-arming is
            # idempotent, so do it and report.
            sent_at = clarification.sent_at
            session.close()
            _arm_expiry(clarification_id, sent_at)
            return (f"clarification {clarification_id} already sent — "
                    f"expiry (re)armed")
        if clarification.status != "approved":
            return (f"clarification {clarification_id} is "
                    f"{clarification.status!r}, not approved — nothing sent")
        inquiry = session.get(Inquiry, clarification.inquiry_id)
        reason = stale_reason(session, clarification, inquiry)
        if reason is not None:
            # the inquiry is no longer waiting on this round (a customer
            # mail re-entered extraction, a newer round replaced it):
            # these questions may already be answered — nothing is sent,
            # and the row closes as superseded so neither a later wait
            # nor an RQ retry can revive it
            supersede(session, clarification)
            session.commit()
            return (f"clarification {clarification_id}: {reason} — draft "
                    f"stale, nothing sent")
        # claim BEFORE the irreversible SMTP call (same at-most-once
        # pattern as follow-ups): previously the mail went out inside
        # send_clarification and the commit came after, so RQ's retry
        # after any failure in between mailed the customer AGAIN
        clarification.status = "sending"
        session.commit()
        try:
            outbound = send_clarification(session, clarification)
        except ClarificationStale as exc:
            # raced past the check above; refused before SMTP. Stale for
            # good (the predicate never turns fresh again): superseded,
            # not back to 'approved' where a later wait would revive it
            session.rollback()
            clarification.status = "superseded"
            clarification.closed_at = datetime.now(timezone.utc)
            session.commit()
            return f"clarification {clarification_id}: {exc}"
        except MailerConnectFailed:
            # provably nothing left the box: release the claim so the
            # RQ retry (or a later re-approve) can run
            session.rollback()
            clarification.status = "approved"
            session.commit()
            raise
        session.commit()
        sent_at = clarification.sent_at

    _arm_expiry(clarification_id, sent_at)
    return f"sent clarification {clarification_id} ({outbound.message_id_header})"


def expire_clarification_job(clarification_id: str):
    with session_scope() as session:
        clarification = session.get(Clarification,
                                    uuid.UUID(clarification_id))
        if clarification is None:
            # wiped since the expiry was armed (demo reset, Art.-17
            # purge): the scheduled job must not land in the failed
            # registry for a row that no longer exists
            return f"clarification {clarification_id}: gone, no expiry"
        if clarification.status != "sent":
            return f"clarification {clarification_id}: {clarification.status!r}, no expiry"
        clarification.status = "expired"
        clarification.closed_at = datetime.now(timezone.utc)
        session.commit()
        return f"clarification {clarification_id} expired unanswered"
