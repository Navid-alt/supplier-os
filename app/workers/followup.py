"""Follow-up stage jobs: act on a touch when its day arrives (skipping
dead chains) — render a customer draft for human approval, or fire an
internal reminder/escalation (in-app item + optional staff mail) — and
send an approved customer touch threaded onto the quote conversation.
Plus the weekly KPI snapshot chain."""

import logging
import uuid
from datetime import datetime, timedelta, timezone

from app.db import session_scope
from app.followups import (
    customer_subject,
    internal_recipient,
    is_internal,
    move,
    quote_inquiry,
    render_draft,
    render_internal,
    status_reason,
)
from app.mailer import (
    InternalRecipientRefused,
    MailerConnectFailed,
    UnresolvedSend,
    mail_enabled,
    send_internal_email,
    send_quote_email,
    sink_only,
)
from app.models import FollowUp

__all__ = ["UnresolvedSend"]  # re-exported: tests and ops tooling catch it here


# the weekly DSGVO redaction chain's cadence (redaction_job re-arms
# itself this far ahead); app.diagnostic states it as the backstop bound
REDACTION_INTERVAL = timedelta(days=7)
KPI_SNAPSHOT_INTERVAL = timedelta(days=7)


def draft_followup_job(followup_id: str):
    """The job armed for every touch at its due time (name kept: jobs
    already sitting in the scheduler reference it)."""
    with session_scope() as session:
        followup = session.get(FollowUp, uuid.UUID(followup_id))
        if followup is not None and is_internal(followup) \
                and followup.status == "sending":
            # same rule as customer mail: the staff mail may have left
            # before the failure that brought us back — a human resolves
            # it (the in-app item stays visible meanwhile)
            raise UnresolvedSend(
                f"followup {followup_id}: a previous internal notification "
                f"attempt is unresolved — the worker will not send it again")
        if followup is None or followup.status != "scheduled":
            return f"followup {followup_id}: nothing to do"
        inquiry = quote_inquiry(session, followup)
        if inquiry.status != "sent":
            move(followup, "cancelled")
            followup.outcome = status_reason(inquiry.status)
            session.commit()
            return f"followup {followup_id}: chain dead ({inquiry.status})"
        if is_internal(followup):
            return _notify_internal(session, followup, inquiry)
        draft = render_draft(session, followup)
        if draft is None:
            # a touch from an older, longer cadence (e.g. the retired
            # 'closing the file' mail): no text exists — never improvise
            move(followup, "cancelled")
            followup.outcome = "keine Vorlage für diesen Kontakt"
            session.commit()
            return f"followup {followup_id}: no template, cancelled"
        followup.draft_email = draft
        move(followup, "drafted")
        session.commit()
        return f"followup {followup_id}: touch {followup.touch_no} drafted"


def _notify_internal(session, followup: FollowUp, inquiry) -> str:
    """D3 reminder / D20 escalation: the in-app item is the primary
    channel; the staff mail is optional (SMTP + a valid staff address)
    and AT-MOST-ONCE via the committed 'sending' claim, exactly like
    customer mail."""
    subject, body = render_internal(session, followup, inquiry)
    followup.draft_email = body           # what the item/mail says
    recipient, why_not = internal_recipient(session, followup, inquiry)
    if recipient is None or not mail_enabled(inquiry):
        move(followup, "due")
        followup.outcome = (why_not or
                            "nur in der App — SMTP nicht konfiguriert")
        session.commit()
        return (f"followup {followup.id}: {followup.kind} due "
                f"(in-app only)")

    followup.recipient = recipient
    move(followup, "sending")
    session.commit()                      # the claim, BEFORE SMTP
    try:
        send_internal_email(recipient, subject, body, kind=followup.kind,
                            inquiry_id=inquiry.id,
                            force_sink=sink_only(inquiry))
    except InternalRecipientRefused:
        # refused before any SMTP contact (config changed underneath us):
        # nothing left the box, the item stays in-app
        session.rollback()
        move(followup, "due")
        followup.outcome = "nur in der App — Empfänger nicht freigegeben"
        session.commit()
        return f"followup {followup.id}: {followup.kind} due (refused)"
    except MailerConnectFailed:
        # provably nothing left the box: release so the retry can run;
        # should every retry fail, the worklist still shows the touch as
        # overdue — the reminder never silently disappears
        session.rollback()
        move(followup, "scheduled")
        session.commit()
        raise
    move(followup, "due")
    followup.sent_at = datetime.now(timezone.utc)
    followup.outcome = None
    session.commit()
    return f"followup {followup.id}: {followup.kind} due, mail to staff"


def send_followup_job(followup_id: str):
    with session_scope() as session:
        followup = session.get(FollowUp, uuid.UUID(followup_id))
        if followup is None:
            return f"followup {followup_id}: gone, nothing sent"
        if followup.status == "sending":
            # SMTP is not transactional: the mail may well have gone out
            # before the failure that brought us back here. Sending again
            # would put a second nudge in the customer's inbox, so this
            # ends in the failed registry for a human instead.
            raise UnresolvedSend(
                f"followup {followup_id}: a previous send attempt left this "
                f"touch unresolved — check the customer's inbox and set the "
                f"status by hand; the worker will not send it again")
        if is_internal(followup):
            # internal touches never take the customer send path
            return f"followup {followup_id}: internal, not a customer send"
        if followup.status != "approved":
            return f"followup {followup_id}: not approved, nothing sent"

        # Claim the send and COMMIT it before the irreversible SMTP call.
        # Previously the mail went out first and the status commit came
        # after: any failure in between (lock timeout, dropped connection)
        # left status='approved', and RQ's retry mailed the customer a
        # second copy of the same nudge.
        move(followup, "sending")
        session.commit()

        inquiry = quote_inquiry(session, followup)
        subject = customer_subject(inquiry)
        try:
            send_quote_email(session, inquiry, subject,
                             followup.draft_email or "", kind="followup")
        except MailerConnectFailed:
            # provably nothing left the box (connect/TLS/login failed):
            # release the claim so the retry can run — without this a
            # plain DNS blip poisoned the touch as 'sending' forever
            session.rollback()
            move(followup, "approved")
            session.commit()
            raise
        move(followup, "sent")
        followup.sent_at = datetime.now(timezone.utc)
        session.commit()
        return f"followup {followup_id}: touch {followup.touch_no} sent"


def kpi_snapshot_job():
    """Weekly self-chaining snapshot (started via scripts.start_kpi_chain).
    Re-arms in a FINALLY like the tender chain: one failing snapshot (bad
    week of data, DB blip) must not end the weekly chain forever. The
    error still propagates to the failed registry."""
    try:
        with session_scope() as session:
            from app.kpi import take_snapshot
            snapshot = take_snapshot(session)
            session.commit()
            return f"kpi snapshot {snapshot.id} written"
    finally:
        from app.workers.queue import rearm_if_not_already_armed
        rearm_if_not_already_armed(
            "followup", kpi_snapshot_job,
            datetime.now(timezone.utc) + KPI_SNAPSHOT_INTERVAL)


def redaction_job():
    """Weekly self-chaining DSGVO retention scrub (S7d; started via
    scripts.start_redaction_chain). Re-arms in a finally like the
    tender chain — a failing scrub must stay visible in the failed
    registry without killing the cadence."""
    try:
        with session_scope() as session:
            from app.redaction import retention_scrub
            stats = retention_scrub(session)
            session.commit()
            logging.getLogger(__name__).info("redaction scrub: %s", stats)
            return stats
    finally:
        from app.workers.queue import rearm_if_not_already_armed
        rearm_if_not_already_armed(
            "followup", redaction_job,
            datetime.now(timezone.utc) + REDACTION_INTERVAL)


def diagnostic_purge_job(batch_id: str):
    """One-shot purge of a Diagnose batch at its purge_after, armed by
    the final report (app.diagnostic.schedule_purge): the report names
    the prospect a date, and the weekly redaction run alone purged up to
    a week later. Idempotent — a batch already purged, not yet due, or
    gone is left alone. A partial failure raises: visible in the failed
    registry, retried by RQ, and the weekly run tries again."""
    from app.diagnostic import purge_batch
    from app.models import DiagnosticBatch
    with session_scope() as session:
        batch = session.get(DiagnosticBatch, uuid.UUID(batch_id))
        now = datetime.now(timezone.utc)
        if (batch is None or batch.purged_at is not None
                or batch.purge_after is None or batch.purge_after > now):
            return f"diagnostic purge {batch_id}: nothing due"
        stats = purge_batch(session, batch, now)
        session.commit()
        if stats["failed"]:
            raise RuntimeError(
                f"diagnostic purge {batch.name}: {stats['failed']} "
                f"Anfrage(n) nicht gelöscht: {stats['errors']}")
        return f"diagnostic purge {batch.name}: {stats['inquiries']} purged"
