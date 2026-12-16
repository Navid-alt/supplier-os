"""Reply classification (LLM point #3): a customer's reply to a SENT
quote -> ONE schema-gated classify call -> a PROPOSAL event the reviewer
confirms. Never an auto-close: this module moves no inquiry; won/lost
stay a human click on the existing outcome path (lost with its reason).

Which replies qualify is decided by intake, not re-guessed here: intake
writes an 'unhandled_reply' evidence event for every HUMAN reply (robots
and bounces never get one) — a reply that arrived while the inquiry was
'sent' is exactly one with from_state='sent'. The job re-checks all of it
at run time (the reviewer may have decided in between).

Transactions mirror the extraction worker: the llm_call row commits on
its own first (observability survives any later failure, including an
invalid answer), the proposal event then commits under the inquiry's
row lock with an idempotency re-check — an RQ retry after that commit
writes nothing twice. Runs on the post-send 'followup' queue."""

import uuid

from sqlalchemy import select

from app.classify import (
    ClassifyInvalid,
    classify_reply,
    proposal_for,
    reply_input_text,
)
from app.config import settings
from app.db import session_scope
from app.models import InboundMessage, Inquiry, InquiryEvent

DETAIL_KEY = "reply_classification"
ACTOR = "worker:classify"


def _llm_configured() -> bool:
    from app.llm import configured
    return configured()


def _events(session, inquiry_id) -> list[InquiryEvent]:
    return session.execute(
        select(InquiryEvent).where(InquiryEvent.inquiry_id == inquiry_id)
    ).scalars().all()


def _is_reply_flag(event: InquiryEvent, message_id) -> bool:
    """Intake's flag for a CUSTOMER's reply. A reviewer's capture note on
    the inquiry ("Telefonat mit Kunde: ...") gets the same evidence event
    with captured_by — staff-written text, an input class the classify
    pack was never qualified on (its goldens are customer mails), and a
    reviewer's own note must not feed the proposal-agreement KPI that
    calibrates the pack on real customer replies."""
    detail = event.detail or {}
    return (bool(detail.get("unhandled_reply"))
            and not detail.get("captured_by")
            and detail.get("inbound_message_id") == str(message_id))


def _is_classification(event: InquiryEvent, message_id) -> bool:
    entry = (event.detail or {}).get(DETAIL_KEY) or {}
    return entry.get("inbound_message_id") == str(message_id)


def skip_reason(session, inquiry: Inquiry | None,
                message: InboundMessage | None, *,
                events: list[InquiryEvent] | None = None) -> str | None:
    """None = this message should be classified now; else why not."""
    if message is None or inquiry is None:
        return "Nachricht/Vorgang nicht gefunden"
    if message.channel == "capture":
        return ("intern erfasste Notiz — klassifiziert werden nur "
                "Kundenmails")
    if inquiry.status != "sent":
        return f"Vorgang ist {inquiry.status}, nicht versendet"
    if events is None:
        events = _events(session, inquiry.id)
    if not any(_is_reply_flag(e, message.id) and e.from_state == "sent"
               for e in events):
        return "keine Kundenantwort auf ein versendetes Angebot"
    if any(_is_classification(e, message.id) for e in events):
        return "bereits klassifiziert"
    return None


def pending_messages(session) -> list[InboundMessage]:
    """Replies on sent inquiries still lacking a classification — the
    sweep for the CLI (LLM configured after the fact, crash between the
    intake commit and the enqueue)."""
    flags = session.execute(
        select(InquiryEvent).where(InquiryEvent.from_state == "sent",
                                   InquiryEvent.to_state == "sent")
        .order_by(InquiryEvent.created_at)).scalars().all()
    candidates: list[tuple[InquiryEvent, uuid.UUID]] = []
    for flag in flags:
        detail = flag.detail or {}
        if detail.get("unhandled_reply") and detail.get("inbound_message_id"):
            candidates.append((flag, uuid.UUID(detail["inbound_message_id"])))
    if not candidates:
        return []
    msg_ids = {msg_id for _, msg_id in candidates}
    inquiry_ids = {flag.inquiry_id for flag, _ in candidates}
    messages = {
        m.id: m
        for m in session.execute(
            select(InboundMessage).where(InboundMessage.id.in_(msg_ids))
        ).scalars()
    }
    inquiries = {
        inq.id: inq
        for inq in session.execute(
            select(Inquiry).where(Inquiry.id.in_(inquiry_ids))
        ).scalars()
    }
    events_by_inquiry: dict = {}
    for ev in session.execute(
        select(InquiryEvent)
        .where(InquiryEvent.inquiry_id.in_(inquiry_ids))
        .order_by(InquiryEvent.created_at)
    ).scalars():
        events_by_inquiry.setdefault(ev.inquiry_id, []).append(ev)

    out = []
    for flag, msg_id in candidates:
        message = messages.get(msg_id)
        inquiry = inquiries.get(flag.inquiry_id)
        if skip_reason(
            session, inquiry, message,
            events=events_by_inquiry.get(flag.inquiry_id, []),
        ) is None:
            out.append(message)
    return out


def enqueue_reply_classification(message_id_header: str | None):
    """Called by the intake paths AFTER their commit. Dormant without an
    LLM configuration (same deliberate-activation pattern as everything
    else); the reply is still flagged for the human by intake."""
    if not message_id_header or not _llm_configured():
        return None
    with session_scope() as session:
        message = session.execute(
            select(InboundMessage).where(
                InboundMessage.message_id_header == message_id_header)
        ).scalars().first()
        inquiry = (session.get(Inquiry, message.inquiry_id)
                   if message is not None else None)
        if skip_reason(session, inquiry, message) is not None:
            return None
        message_id = str(message.id)
    from app.workers.queue import enqueue
    return enqueue("followup", classify_reply_job, message_id)


def classify_reply_job(inbound_message_id: str):
    with session_scope() as session:
        message = session.get(InboundMessage, uuid.UUID(inbound_message_id))
        inquiry = (session.get(Inquiry, message.inquiry_id)
                   if message is not None else None)
        reason = skip_reason(session, inquiry, message)
        if reason is not None:
            return f"classify {inbound_message_id}: skipped — {reason}"

        text = reply_input_text(
            message.subject, message.body_text,
            [a.get("name") for a in (message.attachments or [])])
        try:
            classified = classify_reply(session, text,
                                        inquiry_id=inquiry.id)
        except ClassifyInvalid:
            session.commit()   # the failed llm_call row stays visible
            raise
        session.commit()       # llm_call + prompt_version survive

        # payload: the proposal event, under the row lock so a concurrent
        # duplicate job (or the retry of a committed one) cannot write it
        # twice. No transition — the inquiry stays where it is.
        # A reviewer who decided meanwhile does not void the call: the
        # label is still recorded (proposal vs human outcome is the
        # real-traffic accuracy check), the UI offers it only while sent.
        session.refresh(inquiry, with_for_update=True)
        if any(_is_classification(e, message.id)
               for e in _events(session, inquiry.id)):
            session.rollback()
            return f"classify {inbound_message_id}: already recorded"
        result = classified.result
        # NO evidence text here: events are append-only and outlive the
        # DSGVO scrub; the quote is read back from the llm_call row,
        # which the scrub blanks (app.classify.reply_proposals)
        session.add(InquiryEvent(
            inquiry_id=inquiry.id, from_state=inquiry.status,
            to_state=inquiry.status, actor=ACTOR,
            detail={DETAIL_KEY: {
                "inbound_message_id": str(message.id),
                "label": result.label,
                "confidence": result.confidence,
                "proposal": proposal_for(result),
                "min_confidence": settings.classify_min_confidence,
                "prompt": classified.prompt_key,
                "llm_call_id": str(classified.llm_call_id),
            }}))
        session.commit()
        return (f"classify {inbound_message_id}: {result.label} "
                f"({result.confidence:.2f}) -> proposal "
                f"{proposal_for(result)}")
