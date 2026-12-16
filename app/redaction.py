"""DSGVO redaction (S7d) — the sole sanctioned writer of redacted_at,
promised since migration #001.

Three operations, all deterministic and idempotent:

  retention_scrub(session, now)   everything personal past the
      retention window (settings.retention_months, default 24):
      inbound/outbound message bodies + subjects, the raw .eml and
      attachment files on disk, correction old/new values, llm_call
      response_text + archived request payloads, evidence contact
      persons, reviewer free text (notes, clarification questions),
      the customer reference of shadow-import lines. STRUCTURE
      SURVIVES: events, corrections' field/stage/confirmed, token
      counts, KPIs — every aggregate the pilot report needs remains
      computable. Rows
      already stamped are skipped (idempotent); the stamp is the audit
      trail of the scrub itself.

  (the scrub also purges every Diagnose batch past its purge_after —
  app/diagnostic.py — through purge_inquiry below)

  purge_inquiry(session, inquiry_id, now)   Art. 17 — one data
      subject's request: the same scrub, immediately, for ONE inquiry
      regardless of age — including the inquiry-less staff replies to
      its D3/D20 notices (they quote the customer's address). The inquiry row and its event trail remain
      (statuses and timestamps are not personal data; the CONTENT is
      gone — which holds only because events never carry free text:
      reviewer notes live in reviewer_note, blanked here, and the event
      points at them by id). Full row deletion is deliberately not
      offered — it would break the append-only audit doctrine, and
      Art. 17 requires erasing personal data, not falsifying business
      records.

  purge_contact(session, email, now)   Art. 17 for a contact person
      named by address: purge_inquiry for every inquiry that address
      sent, the customer_contact master-data row DELETED (it would keep
      binding the person's future mail to the customer), shadow lines
      naming the address blanked. Messages the address wrote into
      someone else's inquiry are LISTED, never purged wholesale — that
      inquiry is another person's.

Files: raw .eml / attachment / llm payload files are DELETED from the
raw store; the DB columns that pointed at them keep their paths as
tombstones next to the redacted_at stamp (an auditor can see WHAT was
scrubbed WHEN without any content surviving). Mail-sink files (the
.eml copies of mail the box sank instead of sending, app/mailsink.py)
have no row of their own: past the window they are deleted by their
timestamp, on an Art.-17 purge by their inquiry tag / Message-ID.

Customer master data (customer, customer_domain, customer_contact) is
kept for the business relationship, not by the retention window — the
ERP it is imported from governs it; a contact person's erasure request
goes through purge_contact. Tender-side data needs nothing here:
notices are public publications.
"""

import logging
from datetime import datetime, timezone

from sqlalchemy import select

from app import mailsink, rawstore
from app.config import settings
from app.models import (
    Clarification,
    Correction,
    EvidenceItem,
    FollowUp,
    InboundMessage,
    Inquiry,
    LlmCall,
    OutboundMessage,
    Position,
    Quote,
    ReviewerNote,
    ShadowQuoteLine,
)

logger = logging.getLogger(__name__)


def _cutoff(now: datetime) -> datetime:
    """Real calendar months, not months*30 (the drift made '24 Monate'
    ~23.6 — a compliance statement must mean what it says)."""
    months = settings.retention_months
    month_index = now.month - 1 - months
    year = now.year + month_index // 12
    month = month_index % 12 + 1
    import calendar
    day = min(now.day, calendar.monthrange(year, month)[1])
    return now.replace(year=year, month=month, day=day)


def _scrub_inquiry_texts(session, inquiry_id, now: datetime) -> dict:
    """Customer content that lives OUTSIDE the message tables.

    position.free_text is the customer's verbatim wording, and the
    clarification/follow-up drafts quote their inquiry back to them. The
    retention scrub and the Art.-17 purge both blanked the mail rows and
    left these behind, so a "redacted" inquiry still held the customer's
    own sentences — a false compliance record, which this module exists
    to prevent. specs/confidence stay: canonical technical values, not
    personal data, and the accuracy statistics are computed from them.
    Blanking is idempotent, so these rows need no redacted_at marker of
    their own; only rows that still carry text are counted.

    Reviewer free text too: a clarification round's free-text questions
    (missing_fields entries of kind 'question' — the draft built from
    them was blanked while the questions themselves survived) and the
    reviewer_note rows (outcome/clarification notes, reject reasons),
    which get their redacted_at stamp. The entries keep kind/origin, so
    round statistics stay computable.
    """
    counts = {"positions": 0, "clarifications": 0, "followups": 0,
              "questions": 0, "notes": 0}
    # contract v4: the delivery address is the customer's own text (it
    # can name a person: "z. Hd. Herrn ...") — same fate as free_text
    inquiry = session.get(Inquiry, inquiry_id)
    if inquiry is not None and inquiry.delivery_address is not None:
        inquiry.delivery_address = None
        counts["delivery_address"] = 1
    for position in session.execute(select(Position).where(
            Position.inquiry_id == inquiry_id,
            Position.free_text.is_not(None))).scalars():
        position.free_text = None
        counts["positions"] += 1
    for clarification in session.execute(select(Clarification).where(
            Clarification.inquiry_id == inquiry_id)).scalars():
        if clarification.draft_email is not None:
            clarification.draft_email = None
            counts["clarifications"] += 1
        entries = clarification.missing_fields or []
        asked = [e for e in entries if isinstance(e, dict)
                 and e.get("kind") == "question" and e.get("text")]
        if asked:
            # a NEW list: JSONB changes in place are not tracked
            clarification.missing_fields = [
                {**e, "text": None} if e in asked else e for e in entries]
            counts["questions"] += len(asked)
    for note in session.execute(select(ReviewerNote).where(
            ReviewerNote.inquiry_id == inquiry_id,
            ReviewerNote.redacted_at.is_(None))).scalars():
        note.text = None
        note.redacted_at = now
        counts["notes"] += 1
    quote_ids = [q.id for q in session.execute(
        select(Quote).where(Quote.inquiry_id == inquiry_id)).scalars()]
    if quote_ids:
        for followup in session.execute(select(FollowUp).where(
                FollowUp.quote_id.in_(quote_ids),
                FollowUp.draft_email.is_not(None))).scalars():
            followup.draft_email = None
            counts["followups"] += 1
    return counts


def _scrub_shadow_line(line: ShadowQuoteLine, now: datetime,
                       inquiry_id=None) -> None:
    """customer_ref is the staff export's customer reference as given —
    often the customer's e-mail address or name. Blanked; the inquiry id
    it resolved to (not personal data) takes the place of the missing
    inquiry_ref, so the shadow comparison keeps pairing the line."""
    if inquiry_id is not None and not line.inquiry_ref:
        line.inquiry_ref = str(inquiry_id)
    line.customer_ref = None
    line.redacted_at = now


def _purge_shadow_lines(session, inquiry_id, addresses: set,
                        now: datetime) -> int:
    """Shadow lines that belong to this inquiry (resolved the way the
    report resolves them) or name one of these addresses. Runs BEFORE
    the inquiry's sender_email is blanked: an e-mail customer_ref
    resolves through it."""
    from app.shadow import resolve
    count, cache = 0, {}
    for line in session.execute(select(ShadowQuoteLine).where(
            ShadowQuoteLine.customer_ref.is_not(None),
            ShadowQuoteLine.redacted_at.is_(None))).scalars().all():
        key = (line.inquiry_ref, line.customer_ref, line.inquiry_date)
        if key not in cache:
            cache[key] = resolve(session, line)[0]
        resolved = cache[key]
        named = line.customer_ref.strip().lower() in addresses
        if named or (inquiry_id is not None and resolved == inquiry_id):
            _scrub_shadow_line(line, now, resolved)
            count += 1
    return count


def _delete_file(uri: str | None) -> bool:
    """True = the file is GONE (deleted now or already absent). False =
    it still exists and could not be removed — the caller must NOT
    stamp redacted_at on a false compliance record."""
    if not uri:
        return True
    path = rawstore.resolve(uri)
    if path is None or not path.exists():
        return True
    try:
        path.unlink()
        return True
    except OSError as exc:
        logger.warning("redaction: %s not deletable: %s", path, exc)
        return False


def _scrub_inbound(message: InboundMessage, now: datetime) -> bool:
    ok = _delete_file(message.raw_uri)
    for attachment in message.attachments or []:
        ok = _delete_file(attachment.get("uri")) and ok
        ok = _delete_file(attachment.get("parsed_uri")) and ok
    if not ok:
        return False        # retried next run; no stamp on failure
    message.body_text = None
    message.subject = None
    message.sender_email = None
    message.redacted_at = now
    return True


def _scrub_outbound(message: OutboundMessage, now: datetime) -> None:
    message.body_text = None
    message.subject = None
    message.recipient = "entfernt"    # NOT NULL column; personal data
    message.redacted_at = now         # (review find: it survived both
                                      # scrub paths)


def _scrub_correction(correction: Correction, now: datetime) -> None:
    # confirmation vs correction is a KPI fact, not personal data: a row
    # written before correction.confirmed existed carries it only in the
    # values about to be blanked (both None afterwards would read as a
    # confirmation and erase the correction from the KPIs)
    if correction.confirmed is None:
        correction.confirmed = correction.old_value == correction.new_value
    correction.old_value = None
    correction.new_value = None
    correction.redacted_at = now


def _scrub_llm_call(call: LlmCall, now: datetime) -> bool:
    if not _delete_file(call.request_uri):
        return False
    call.response_text = None
    call.redacted_at = now
    return True


def retention_scrub(session, now: datetime | None = None) -> dict:
    """One pass over everything past the window. The caller commits."""
    now = now or datetime.now(timezone.utc)
    cutoff = _cutoff(now)
    stats = {"inbound": 0, "outbound": 0, "corrections": 0,
             "llm_calls": 0, "evidence_contacts": 0, "inquiries": 0,
             "file_failures": 0}

    for message in session.execute(select(InboundMessage).where(
            InboundMessage.created_at < cutoff,
            InboundMessage.redacted_at.is_(None))).scalars():
        if _scrub_inbound(message, now):
            stats["inbound"] += 1
        else:
            stats["file_failures"] += 1
    for message in session.execute(select(OutboundMessage).where(
            OutboundMessage.created_at < cutoff,
            OutboundMessage.redacted_at.is_(None))).scalars():
        _scrub_outbound(message, now)
        stats["outbound"] += 1
    for correction in session.execute(select(Correction).where(
            Correction.created_at < cutoff,
            Correction.redacted_at.is_(None))).scalars():
        _scrub_correction(correction, now)
        stats["corrections"] += 1
    for call in session.execute(select(LlmCall).where(
            LlmCall.created_at < cutoff,
            LlmCall.redacted_at.is_(None))).scalars():
        if _scrub_llm_call(call, now):
            stats["llm_calls"] += 1
        else:
            stats["file_failures"] += 1
    # shadow-import lines BEFORE the inquiries' sender_email goes below:
    # an e-mail customer_ref resolves through it
    from app.shadow import resolve
    stats["shadow_lines"] = 0
    for line in session.execute(select(ShadowQuoteLine).where(
            ShadowQuoteLine.created_at < cutoff,
            ShadowQuoteLine.customer_ref.is_not(None),
            ShadowQuoteLine.redacted_at.is_(None))).scalars().all():
        _scrub_shadow_line(line, now, resolve(session, line)[0])
        stats["shadow_lines"] += 1
    for item in session.execute(select(EvidenceItem).where(
            EvidenceItem.created_at < cutoff,
            EvidenceItem.contact_person.is_not(None),
            EvidenceItem.redacted_at.is_(None))).scalars():
        item.contact_person = None
        item.redacted_at = now
        stats["evidence_contacts"] += 1
    # the inquiry-level identifier must not outlive its messages
    # (review find: inquiry.sender_email survived retention forever)
    for inquiry in session.execute(select(Inquiry).where(
            Inquiry.created_at < cutoff)).scalars():
        for key, count in _scrub_inquiry_texts(session, inquiry.id,
                                               now).items():
            stats[key] = stats.get(key, 0) + count
        if inquiry.sender_email is not None:
            inquiry.sender_email = None
            stats["inquiries"] += 1
    deleted, failed = mailsink.purge_older_than(cutoff)
    stats["outbox_files"] = deleted
    stats["file_failures"] += failed
    # Diagnose batches: 30 days after their report, every sample goes
    # the Art.-17 way — regardless of the retention window
    from app.diagnostic import purge_due_batches
    due = purge_due_batches(session, now)
    stats["diagnostic_batches"] = due["batches"]
    stats["diagnostic_failures"] = due["failed"]
    if stats["file_failures"]:
        logger.warning(
            "redaction: %s Datei(en) nicht löschbar — Zeilen NICHT "
            "gestempelt, nächster Lauf versucht erneut",
            stats["file_failures"],
        )
    session.flush()
    return stats


def _staff_replies_about(session, inquiry_id, addresses: set) -> list:
    """Inquiry-less staff_reply rows that carry this data subject's
    content: a reply to (or a copy of) a D3/D20 notice names the
    customer in subject and quoted body. Linked by about_inquiry_id
    (the notice's tagged Message-ID); rows recorded before that link
    existed are found by what they contain — the inquiry id (the
    notice's 'Vorgang' link) or one of the inquiry's addresses."""
    from sqlalchemy import or_

    from app.models import STAFF_REPLY_CHANNEL
    needles = sorted({str(inquiry_id)} | {a for a in addresses if a})
    mentions = [column.icontains(needle, autoescape=True)
                for needle in needles
                for column in (InboundMessage.subject,
                               InboundMessage.body_text)]
    return session.execute(select(InboundMessage).where(
        InboundMessage.channel == STAFF_REPLY_CHANNEL,
        InboundMessage.redacted_at.is_(None),
        or_(InboundMessage.about_inquiry_id == inquiry_id, *mentions))
        .order_by(InboundMessage.received_at)).scalars().all()


def purge_inquiry(session, inquiry_id, now: datetime | None = None
                  ) -> dict:
    """Art. 17: one inquiry's personal content, gone now. The caller
    commits. Raises on an unknown inquiry — a purge that silently did
    nothing would be a false compliance record."""
    now = now or datetime.now(timezone.utc)
    inquiry = session.get(Inquiry, inquiry_id)
    if inquiry is None:
        raise ValueError(f"unbekannte Anfrage: {inquiry_id}")
    stats = {"inbound": 0, "outbound": 0, "corrections": 0,
             "llm_calls": 0, "file_failures": 0}
    # first, while the addresses are still there to resolve and match
    from app.demobox import inquiry_addresses
    addresses = {a.strip().lower()
                 for a in inquiry_addresses(session, inquiry.id) if a}
    stats["shadow_lines"] = _purge_shadow_lines(session, inquiry.id,
                                                addresses, now)
    for message in session.execute(select(InboundMessage).where(
            InboundMessage.inquiry_id == inquiry.id,
            InboundMessage.redacted_at.is_(None))).scalars():
        if _scrub_inbound(message, now):
            stats["inbound"] += 1
        else:
            stats["file_failures"] += 1
    for message in session.execute(select(OutboundMessage).where(
            OutboundMessage.inquiry_id == inquiry.id,
            OutboundMessage.redacted_at.is_(None))).scalars():
        _scrub_outbound(message, now)
        stats["outbound"] += 1
    for correction in session.execute(select(Correction).where(
            Correction.inquiry_id == inquiry.id,
            Correction.redacted_at.is_(None))).scalars():
        _scrub_correction(correction, now)
        stats["corrections"] += 1
    for call in session.execute(select(LlmCall).where(
            LlmCall.inquiry_id == inquiry.id,
            LlmCall.redacted_at.is_(None))).scalars():
        if _scrub_llm_call(call, now):
            stats["llm_calls"] += 1
        else:
            stats["file_failures"] += 1
    stats["staff_replies"] = 0
    for message in _staff_replies_about(session, inquiry.id, addresses):
        if _scrub_inbound(message, now):
            stats["staff_replies"] += 1
        else:
            stats["file_failures"] += 1
    stats.update(_scrub_inquiry_texts(session, inquiry.id, now))
    # the sunk copies of this inquiry's mail: tagged with it, or carrying
    # a Message-ID its outbound rows recorded (those survive the scrub)
    message_ids = session.execute(
        select(OutboundMessage.message_id_header)
        .where(OutboundMessage.inquiry_id == inquiry.id)).scalars().all()
    deleted, failed = mailsink.purge_inquiry(inquiry.id, message_ids)
    stats["outbox_files"] = deleted
    stats["file_failures"] += failed
    inquiry.sender_email = None
    session.flush()
    if stats["file_failures"]:
        raise RuntimeError(
            f"Art.-17-Purge unvollständig: {stats['file_failures']} "
            f"Datei(en) nicht löschbar — {stats}")
    return stats


def purge_contact(session, email: str, now: datetime | None = None
                  ) -> dict:
    """Art. 17 for a contact person named by e-mail address (review
    find: the customer_contact row — name + exact address — had no
    erasure path and kept binding the person's future mail). Every
    inquiry this address sent goes the purge_inquiry way, the contact
    row is DELETED (master data, not append-only), shadow lines naming
    the address are blanked. Messages the address wrote into another
    person's inquiry are only LISTED ('other_inquiries'): purging that
    inquiry would erase someone else's request — a human decides.
    The caller commits; raises like purge_inquiry on a file failure."""
    from sqlalchemy import func

    from app.models import STAFF_REPLY_CHANNEL, CustomerContact
    now = now or datetime.now(timezone.utc)
    email = (email or "").strip().lower()
    if "@" not in email:
        raise ValueError(f"keine E-Mail-Adresse: {email!r}")
    stats = {"inquiries": 0, "contacts": 0, "shadow_lines": 0,
             "other_inquiries": []}
    own = session.execute(select(Inquiry.id).where(
        func.lower(Inquiry.sender_email) == email)
        .order_by(Inquiry.created_at)).scalars().all()
    for inquiry_id in own:
        result = purge_inquiry(session, inquiry_id, now)
        stats["inquiries"] += 1
        stats["shadow_lines"] += result.get("shadow_lines", 0)
    others = session.execute(
        select(InboundMessage.inquiry_id).where(
            func.lower(InboundMessage.sender_email) == email,
            InboundMessage.inquiry_id.is_not(None),
            InboundMessage.channel != STAFF_REPLY_CHANNEL,
            InboundMessage.redacted_at.is_(None))
        .distinct()).scalars().all()
    stats["other_inquiries"] = sorted(str(i) for i in others
                                      if i not in own)
    for contact in session.execute(select(CustomerContact).where(
            CustomerContact.email == email)).scalars().all():
        session.delete(contact)
        stats["contacts"] += 1
    stats["shadow_lines"] += _purge_shadow_lines(session, None, {email},
                                                 now)
    session.flush()
    return stats
