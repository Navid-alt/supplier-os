"""Parsing stage worker: received -> parsing -> extracting.

Turns every parseable attachment of the inquiry's message into stored
canonical text (raw_store/parsed/), records per-attachment outcomes on the
message's attachment metadata, then hands off to extraction. Failures are
per-attachment — one corrupt file never blocks the inquiry; a fully failed
job retries 3x and lands visibly in the failed registry."""

import uuid

from sqlalchemy import inspect, select

from app.db import SessionLocal
from app.models import InboundMessage, Inquiry
from app.parsing import parse_attachment
from app.state_machine import S, transition


def _parse_and_store(message: InboundMessage) -> list[dict]:
    from app import rawstore
    base = rawstore.root() / "parsed"
    base.mkdir(parents=True, exist_ok=True)
    # the session whose transaction the parsed files belong to (None for
    # a detached or unmapped message: nothing to tie them to)
    state = inspect(message, raiseerr=False)
    owner = state.session if state is not None else None
    updated = []
    for entry in message.attachments or []:
        entry = dict(entry)
        if entry.get("uri"):
            try:
                payload = rawstore.resolve(entry["uri"]).read_bytes()
            except OSError as exc:
                # per-attachment containment covers the READ too: one
                # missing/unreadable raw file failed the whole job and
                # blocked the inquiry, instead of being recorded on the
                # one attachment it concerns
                entry["parse_status"] = "failed"
                entry["parse_error"] = f"{type(exc).__name__}: {exc}"
                updated.append(entry)
                continue
            result = parse_attachment(entry.get("name", ""),
                                      entry.get("mime", ""), payload)
            entry["parse_status"] = result.status
            if result.status == "parsed":
                out = base / f"{uuid.uuid4().hex}.txt"
                out.write_text(result.text, encoding="utf-8")
                entry["parsed_uri"] = rawstore.relativize(out)
                # the attachment's text: gone again if this transaction
                # never commits (a failed or raced job), never an orphan
                rawstore.discard_unless_committed(owner,
                                                  entry["parsed_uri"])
                entry["parser"] = result.parser
            elif result.error:
                entry["parse_error"] = result.error
        else:
            entry.setdefault("parse_status", "unsupported")
        updated.append(entry)
    return updated


def parse_inquiry(inquiry_id: str):
    session = SessionLocal()
    try:
        inquiry = session.get(Inquiry, uuid.UUID(inquiry_id))
        if inquiry is None:
            return f"parse {inquiry_id}: not found"
        transition(session, inquiry, S.PARSING, actor="worker:parsing")
        message = session.execute(
            select(InboundMessage)
            .where(InboundMessage.inquiry_id == inquiry.id)
            .order_by(InboundMessage.received_at.desc())
        ).scalars().first()
        parsed = unsupported = 0
        if message is not None and message.attachments:
            updated = _parse_and_store(message)
            message.attachments = updated  # reassignment marks JSONB dirty
            parsed = sum(e.get("parse_status") == "parsed" for e in updated)
            unsupported = sum(e.get("parse_status") in ("unsupported", "failed")
                              for e in updated)
        transition(session, inquiry, S.EXTRACTING, actor="worker:parsing",
                   detail={"attachments_parsed": parsed,
                           "attachments_unparseable": unsupported} if
                   (parsed or unsupported) else None)
        session.commit()
    finally:
        session.close()

    from app.workers.extraction import extract_inquiry
    from app.workers.queue import enqueue
    enqueue("extraction", extract_inquiry, inquiry_id)
    return f"parsed {inquiry_id}: {parsed} attachment(s)"
