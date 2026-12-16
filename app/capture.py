"""Capture path (brief M1): the dead-simple way in for everything that
never arrives as a mail — a phone note, a WhatsApp screenshot, a photo
of a handwritten list, a file off a USB stick.

The reviewer's upload is BUILT INTO AN RFC822 MESSAGE and fed to the
SAME ingestion core as the mailbox (app.intake.ingest_eml): raw .eml
archived, Message-ID dedupe, duplicate suspicion, customer matching,
language, then the ordinary pipeline. No second intake code path to
drift from the first.

  - Idempotent by design: the Message-ID is derived from a capture_id
    the form generates once. A double click or a resend after a queue
    outage lands on the dedupe path (which re-arms a stuck inquiry) —
    never a second inquiry. A new form = a new id = a new inquiry.
  - No known address: From is CAPTURE_PLACEHOLDER (RFC 2606 .invalid,
    undeliverable by construction); the inquiry is stored WITHOUT a
    sender and flagged. gap_check then parks gaps as 'Rückfrage
    telefonisch klären' instead of drafting a mail nobody can receive.
  - A capture with inquiry_id is the ANSWER to an existing inquiry (the
    customer called back): threaded onto that inquiry's own Message-ID,
    it takes the reply path — closes the round, re-extracts the whole
    conversation.
  - channel='capture' and the capturing reviewer are passed to
    ingest_eml by the authenticated route — never read back from
    headers, so no inbound mail can pose as an internal capture.
"""

import email.policy
import email.utils
import re
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from email.message import EmailMessage

from sqlalchemy import select

from app.intake import (
    ATTACHMENT_SIZE_CAP,
    CAPTURE_PLACEHOLDER,
    IngestResult,
    ingest_eml,
    match_customer,
    unmailable_reason,
)
from app.models import InboundMessage, Inquiry, InquiryEvent, OutboundMessage
from app.state_machine import S, transition
from app.time_utils import VIENNA

CAPTURE_DOMAIN = "capture.invalid"
MAX_CAPTURE_FILES = 20
MAX_NOTE_CHARS = 100_000
# the whole request: every file at the attachment cap would be 500 MB —
# a phone-note upload never needs that; the reverse proxy should cap too
MAX_CAPTURE_BYTES = 100 * 1024 * 1024
_EMAIL_RE = re.compile(r"^[^@\s<>\"',;]+@[^@\s<>\"',;]+\.[^@\s<>\"',;]+$")
_CAPTURE_ID_RE = re.compile(r"^[0-9a-fA-F-]{8,64}$")
# states where re-binding the customer is still harmless: nothing priced
_PRE_PRICING = {S.RECEIVED.value, S.PARSING.value, S.EXTRACTING.value,
                S.GAP_CHECK.value, S.AWAITING_CLARIFICATION.value}


class CaptureError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status
        self.message = message


@dataclass
class CaptureFile:
    name: str
    mime: str
    payload: bytes


def normalize_address(value: str | None) -> str | None:
    """A usable sender address or None; raises on something that is
    neither empty nor an address (a typo must not become the recipient
    of the quote)."""
    value = (value or "").strip()
    if not value:
        return None
    # length first: the pattern below backtracks on a long dotted domain,
    # and RFC 5321 caps a path at 254 characters anyway
    address = (email.utils.parseaddr(value[:512])[1].strip().lower()
               if len(value) <= 512 else "")
    if not address or len(address) > 254 or not _EMAIL_RE.match(address):
        raise CaptureError(422, f"Keine gültige E-Mail-Adresse: {value!r}")
    return address


def _clean_header(value: str | None, limit: int = 300) -> str:
    # one line, bounded: a CR/LF would be header injection
    return " ".join((value or "").split())[:limit]


def _safe_mime(mime: str | None) -> tuple[str, str]:
    mime = (mime or "").split(";")[0].strip().lower()
    if "/" not in mime:
        return "application", "octet-stream"
    maintype, subtype = mime.split("/", 1)
    # message/* and multipart/* need a parsed object, not bytes; the
    # parser routes by extension first (.eml), so octet-stream is safe
    if maintype in ("message", "multipart") or not re.fullmatch(
            r"[a-z0-9][a-z0-9.+-]*", subtype or "") \
            or not re.fullmatch(r"[a-z]+", maintype):
        return "application", "octet-stream"
    return maintype, subtype


def thread_anchor(session, inquiry_id) -> str:
    """A Message-ID that reply routing resolves to this inquiry: its own
    first inbound message, else any mail we sent on it."""
    for model, order in ((InboundMessage, InboundMessage.received_at),
                         (OutboundMessage, OutboundMessage.sent_at)):
        header = session.execute(
            select(model.message_id_header)
            .where(model.inquiry_id == inquiry_id,
                   model.message_id_header.is_not(None))
            .order_by(order)).scalars().first()
        if header:
            return header
    raise CaptureError(409, "Vorgang hat keine Nachrichten-ID — Notiz "
                            "kann nicht zugeordnet werden")


def build_capture_eml(*, note: str, files: list[CaptureFile],
                      sender_email: str | None, subject: str,
                      reviewer: str, capture_id: str,
                      in_reply_to: str | None = None,
                      now: datetime | None = None) -> bytes:
    now = now or datetime.now(timezone.utc)
    msg = EmailMessage(policy=email.policy.SMTP)
    msg["From"] = sender_email or f'"Erfasste Anfrage" <{CAPTURE_PLACEHOLDER}>'
    msg["To"] = f"erfassung@{CAPTURE_DOMAIN}"
    msg["Subject"] = subject
    msg["Date"] = email.utils.format_datetime(now)
    msg["Message-ID"] = f"<capture-{capture_id}@{CAPTURE_DOMAIN}>"
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    # audit copy inside the archived .eml; ingestion never reads it back
    msg["X-Captured-By"] = _clean_header(reviewer)
    msg.set_content(note or "")
    for f in files:
        maintype, subtype = _safe_mime(f.mime)
        msg.add_attachment(f.payload, maintype=maintype, subtype=subtype,
                           filename=_clean_header(f.name, 180) or "datei")
    return msg.as_bytes()


def submit_capture(session, *, reviewer: str, note: str | None,
                   files: list[CaptureFile], sender_email: str | None = None,
                   subject: str | None = None, capture_id: str | None = None,
                   inquiry_id=None, now: datetime | None = None
                   ) -> IngestResult:
    """Validate, build, ingest. Caller commits, then dispatches."""
    note = (note or "").strip()
    if not note and not files:
        raise CaptureError(422, "Bitte eine Notiz oder mindestens eine "
                                "Datei erfassen")
    if len(note) > MAX_NOTE_CHARS:
        raise CaptureError(413, f"Notiz zu lang (max. {MAX_NOTE_CHARS} "
                                f"Zeichen)")
    if len(files) > MAX_CAPTURE_FILES:
        raise CaptureError(413, f"Zu viele Dateien (max. "
                                f"{MAX_CAPTURE_FILES})")
    for f in files:
        if len(f.payload) > ATTACHMENT_SIZE_CAP:
            raise CaptureError(413, f"Datei {f.name!r} ist größer als "
                                    f"{ATTACHMENT_SIZE_CAP // (1024 * 1024)}"
                                    f" MB")
    if capture_id is not None and not _CAPTURE_ID_RE.match(capture_id):
        raise CaptureError(422, "Ungültige capture_id")
    capture_id = (capture_id or uuid.uuid4().hex).replace("-", "").lower()
    address = normalize_address(sender_email)

    in_reply_to = None
    if inquiry_id is not None:
        if session.get(Inquiry, inquiry_id) is None:
            raise CaptureError(404, "Vorgang nicht gefunden")
        in_reply_to = thread_anchor(session, inquiry_id)
        subject = subject or "Notiz zum Vorgang"
    else:
        # customer-facing: the quote mail threads as "AW: <subject>"
        local = (now or datetime.now(timezone.utc)).astimezone(VIENNA)
        subject = subject or f"Ihre Anfrage vom {local:%d.%m.%Y}"

    raw = build_capture_eml(
        note=note, files=files, sender_email=address,
        subject=_clean_header(subject), reviewer=reviewer,
        capture_id=capture_id, in_reply_to=in_reply_to, now=now)
    return ingest_eml(session, raw, channel="capture", captured_by=reviewer)


def set_sender(session, inquiry_id, raw_address: str, actor: str) -> dict:
    """Fill in the sender of an inquiry that has none the system may
    mail (phone capture, forward without an original). Only then — a
    real customer address is never overwritten here. Writes its
    correction row in the same transaction; re-binds the customer only
    while nothing is priced (a later binding would silently change the
    next quote version's conditions). A phone-parked inquiry resumes:
    re-extraction -> gap_check drafts the mail it could not before."""
    from app.review import record_correction

    inquiry = session.get(Inquiry, inquiry_id)
    if inquiry is None:
        raise CaptureError(404, "Vorgang nicht gefunden")
    if inquiry.status in (S.WON.value, S.LOST.value):
        raise CaptureError(409, "Vorgang ist abgeschlossen")
    current_reason = unmailable_reason(inquiry.sender_email)
    if current_reason is None:
        raise CaptureError(409, "Vorgang hat bereits einen E-Mail-Absender")
    address = normalize_address(raw_address)
    if address is None:
        raise CaptureError(422, "E-Mail-Adresse fehlt")
    new_reason = unmailable_reason(address)
    if new_reason is not None:
        raise CaptureError(422, f"Adresse nicht verwendbar: {new_reason}")

    old = inquiry.sender_email
    inquiry.sender_email = address
    record_correction(session, inquiry.id, "inquiry", inquiry.id,
                      "sender_email", old, address, actor, inquiry.status)
    out = {"sender_email": address, "customer": None, "resumed": False}
    if inquiry.customer_id is None:
        if inquiry.status in _PRE_PRICING:
            match = match_customer(session, address)
            if match.customer is not None:
                inquiry.customer_id = match.customer.id
                record_correction(session, inquiry.id, "inquiry",
                                  inquiry.id, "customer_id", None,
                                  match.customer.id, actor, inquiry.status)
                out["customer"] = match.customer.name
        else:
            out["note"] = ("Kundenzuordnung unverändert — Preise sind "
                           "bereits berechnet")
    if inquiry.status == S.AWAITING_CLARIFICATION.value and _phone_parked(
            session, inquiry.id):
        from app.clarifications import supersede_unsent
        transition(session, inquiry, S.EXTRACTING, actor=actor,
                   detail={"sender_added": True})
        # the wait ended: nothing drafted for it may go out later
        supersede_unsent(session, inquiry.id)
        out["resumed"] = True
    return out


def _phone_parked(session, inquiry_id) -> bool:
    return _phone_detail(session, inquiry_id) is not None


def _phone_detail(session, inquiry_id) -> dict | None:
    """The phone-clarification park of the CURRENT wait, if that is why
    the inquiry is waiting (the latest ->awaiting_clarification event)."""
    event = session.execute(
        select(InquiryEvent)
        .where(InquiryEvent.inquiry_id == inquiry_id,
               InquiryEvent.to_state == S.AWAITING_CLARIFICATION.value)
        .order_by(InquiryEvent.created_at.desc())).scalars().first()
    detail = (event.detail or {}) if event is not None else {}
    return detail if detail.get("phone_clarification") else None


def _labeled_gaps(session, inquiry, gaps: list) -> list[dict]:
    """The phone park's open gaps with the German label and display value
    the review's gap panel uses (app.review.parked_reason) — the gap
    engine reports fields by key ('quantity', 'temperatur'), and a
    UI-side label table showed 'Position 1: quantity fehlt' next to the
    gap panel's 'Menge'."""
    from app.gap_check import field_label, load_matrix
    from app.models import Position
    from app.review_queries import display_value
    matrix = load_matrix(session)
    family = dict(session.execute(
        select(Position.line_no, Position.product_family)
        .where(Position.inquiry_id == inquiry.id)).all())
    return [{**g, "label": field_label(matrix, family.get(g.get("line_no")),
                                       g.get("field", "")),
             "value": display_value(g.get("field", ""), g.get("value"))}
            for g in gaps]


def intake_view(session, inquiry_id) -> dict:
    """Everything the review page shows about HOW the inquiry came in:
    channel, capturer/forwarder, language, flags, customer + match
    basis, mailability, the phone-clarification park with its open gaps,
    and the 'wie letztes Mal' reference with the old quote read-only."""
    from app.intake import intake_badges
    from app.models import Customer
    from app.references import reference_view

    inquiry = session.get(Inquiry, inquiry_id)
    if inquiry is None:
        raise CaptureError(404, "Vorgang nicht gefunden")
    genesis = session.execute(
        select(InquiryEvent.detail)
        .where(InquiryEvent.inquiry_id == inquiry.id,
               InquiryEvent.from_state.is_(None))).scalars().first()
    channel = session.execute(
        select(InboundMessage.channel)
        .where(InboundMessage.inquiry_id == inquiry.id)
        .order_by(InboundMessage.received_at)).scalars().first()
    customer = (session.get(Customer, inquiry.customer_id)
                if inquiry.customer_id else None)
    phone = (_phone_detail(session, inquiry.id)
             if inquiry.status == S.AWAITING_CLARIFICATION.value else None)
    return {
        **intake_badges(inquiry, genesis, channel),
        "sender_email": inquiry.sender_email,
        "customer": ({"id": str(customer.id), "name": customer.name,
                      "erp_customer_no": customer.erp_customer_no}
                     if customer else None),
        "phone_clarification": ({
            "reason": phone.get("reason"),
            "open_gaps": _labeled_gaps(session, inquiry,
                                       phone.get("open_gaps", [])),
            "unknown_family": phone.get("unknown_family", [])}
            if phone else None),
        "reference": reference_view(session, inquiry),
    }
