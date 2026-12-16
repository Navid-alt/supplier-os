"""Outbound mail. Sends an approved clarification via SMTP, threads it
onto the customer's original message (In-Reply-To), records our
Message-ID in outbound_message — the row that makes the reply-routing
airtight — and moves the inquiry to awaiting_clarification.

Dev posture: sends from the intake mailbox account (GMX). The
customer-credential send path for pilots is a standing open decision.
Empty SMTP_HOST = sending disabled, same dormant pattern as everything
else. MAIL_SINK_DIR set = every mail is written to the sink directory
instead of SMTP (app/mailsink.py) — the handover the callers see is
the same."""

import re
import smtplib
import ssl
import uuid
from datetime import datetime, timezone
from email.message import EmailMessage
from email.utils import make_msgid

from sqlalchemy import select
from sqlalchemy.orm import Session

from app import mailsink
from app.clarifications import (  # noqa: F401 — re-exported
    SENDABLE_CLARIFICATION_STATES,
    stale_reason,
)
from app.config import settings
from app.customer_language import (
    REPLY_PREFIX,
    all_closings,
    customer_language,
)
from app.models import Clarification, InboundMessage, Inquiry, OutboundMessage
from app.state_machine import S, transition

SIGNATURE = "\n\nMit freundlichen Grüßen\nIhr Vertriebsteam"
# per customer language (app.customer_language): an English inquiry
# gets the English signature, everything else the German one
SIGNATURES = {"de": SIGNATURE, "en": "\n\nKind regards\nYour sales team"}
# subject of a clarification whose inquiry carries no subject to reply to
CLARIFICATION_SUBJECT = {"de": "Rückfrage zu Ihrer Anfrage",
                         "en": "Question regarding your inquiry"}


def _with_signature(body: str, lang: str = "de") -> str:
    """Append the system signature exactly once, in the customer's
    language. The draft prompt tells the LLM to END with the Grußformel
    ('Mit freundlichen Grüßen' / 'Kind regards', and no name — 'die
    ergänzt das Versandsystem'), so blindly appending SIGNATURE sent
    the customer a mail closing with the Grussformel TWICE. Closings of
    BOTH languages are stripped: a hand-written German text on an
    English inquiry would otherwise close twice, in two languages."""
    trimmed = (body or "").rstrip()
    lowered = trimmed.lower().rstrip(".,!")
    for closing in all_closings():
        if lowered.endswith(closing):
            trimmed = trimmed[:len(lowered) - len(closing)].rstrip()
            break
    return trimmed + SIGNATURES.get(lang, SIGNATURE)


class MailerNotConfigured(Exception):
    pass


class ClarificationStale(Exception):
    """The inquiry is no longer waiting on this round (e.g. a customer
    mail re-entered extraction while the draft waited, or a newer round
    replaced it) — raised before anything is sent."""


class InternalRecipientRefused(Exception):
    """An internal notification addressed outside the configured staff."""


class UnresolvedSend(Exception):
    """One delivery attempt was already made (a committed 'sending'
    claim) and its outcome is unknown — a human resolves it; workers
    never retry it."""


class MailerConnectFailed(Exception):
    """The SMTP session died BEFORE the message was handed over
    (connect / STARTTLS / login). Nothing can have reached the customer,
    so callers that claim a 'sending' status may safely release the
    claim and let the retry run — unlike a failure during or after
    send_message, whose outcome is unknowable."""


def _smtp_credentials():
    host = settings.smtp_host
    if not host:
        raise MailerNotConfigured("SMTP_HOST missing in .env")
    return (host, settings.smtp_port,
            settings.smtp_user or settings.imap_user,
            settings.smtp_password or settings.imap_password)


def mail_enabled(inquiry: Inquiry | None = None) -> bool:
    """Can a mail be handed over at all — SMTP configured or the sink
    active. (Internal notifications fall back to in-app only when not.)"""
    return (mailsink.active() or bool(settings.smtp_host)
            or (inquiry is not None and sink_only(inquiry)))


def sink_only(inquiry: Inquiry) -> bool:
    """A Diagnose sample (a prospect's redacted mail, run through the
    demo box) never mails anyone — whatever the box is configured for,
    its mail goes to the sink."""
    return inquiry.diagnostic_batch_id is not None


# Staff-only mails (internal follow-up touches, magic links) carry this
# tag in their Message-ID. They have no outbound_message row, so a staff
# member answering one would otherwise reach intake as a brand-new
# customer inquiry; intake recognises the tag in In-Reply-To/References
# and records the reply without an inquiry (app.intake, staff_reply) —
# and in the mail's OWN Message-ID when the notification itself lands
# in the intake mailbox (own_mail).
INTERNAL_MSGID_TAG = "sos-intern"
_INTERNAL_MSGID_RE = re.compile(r"\." + INTERNAL_MSGID_TAG + r"@", re.I)
# an internal notification about an inquiry: <...i<hex>.sos-intern@...>
_INTERNAL_INQUIRY_RE = re.compile(
    r"\.i([0-9a-f]{32})\." + INTERNAL_MSGID_TAG + r"@", re.I)


def is_internal_message_id(message_id: str | None) -> bool:
    return bool(message_id) and bool(_INTERNAL_MSGID_RE.search(message_id))


def internal_message_inquiry(message_id: str | None) -> uuid.UUID | None:
    """The inquiry an internal notification was about, from its own
    Message-ID (None: not internal, or sent without one / before ids
    were tagged). A staff reply quoting a D3/D20 notice carries the
    customer's address; this is how the Art.-17 purge finds it."""
    found = _INTERNAL_INQUIRY_RE.search(message_id or "")
    return uuid.UUID(found.group(1)) if found else None


def _deliver(to: str, subject: str, body: str,
             in_reply_to: str | None = None,
             attachment: tuple[str, bytes, str] | None = None,
             extra_headers: dict | None = None,
             internal: bool = False, *, kind: str = "mail",
             inquiry_id=None, force_sink: bool = False) -> EmailMessage:
    """Build + hand over one mail; returns the sent message (its
    Message-ID is what outbound_message rows record). attachment =
    (filename, payload, mime like 'application/pdf'). internal=True tags
    the Message-ID so a staff reply is never taken for a customer mail.

    The handover is SMTP, or the mail sink when it is active (or
    force_sink): kind/inquiry_id then label the sunk file. A sink write
    that fails leaves no file, so it raises MailerConnectFailed exactly
    like an SMTP session that died before the send — the callers'
    claim release stays correct."""
    sink = mailsink.sink_dir(force=force_sink)
    if sink is not None:
        user = mailsink.sender_address()
    else:
        host, port, user, password = _smtp_credentials()
    msg = EmailMessage()
    msg["From"] = user
    msg["To"] = to
    msg["Subject"] = subject
    idstring = None
    if internal:
        idstring = INTERNAL_MSGID_TAG
        if inquiry_id is not None:
            idstring = (f"i{uuid.UUID(str(inquiry_id)).hex}."
                        f"{INTERNAL_MSGID_TAG}")
    msg["Message-ID"] = make_msgid(idstring=idstring,
                                   domain=user.rsplit("@", 1)[-1])
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
        msg["References"] = in_reply_to
    for name, value in (extra_headers or {}).items():
        msg[name] = value
    msg.set_content(body)
    if attachment is not None:
        filename, payload, mime = attachment
        maintype, subtype = mime.split("/", 1)
        msg.add_attachment(payload, maintype=maintype, subtype=subtype,
                           filename=filename)
    if sink is not None:
        try:
            mailsink.write(msg, kind=kind, inquiry_id=inquiry_id,
                           force=force_sink)
        except OSError as exc:
            raise MailerConnectFailed(f"mail sink: {exc}") from exc
        return msg
    try:
        smtp = smtplib.SMTP(host, port, timeout=60)
    except Exception as exc:
        raise MailerConnectFailed(f"connect: {exc}") from exc
    with smtp:
        try:
            # verified TLS: smtplib's default starttls context does NOT
            # check certificates -- an on-path attacker could present any
            # cert and read the mailbox password
            smtp.starttls(context=ssl.create_default_context())
            smtp.login(user, password)
        except Exception as exc:
            raise MailerConnectFailed(f"session setup: {exc}") from exc
        smtp.send_message(msg)
    return msg


def _original_message(session: Session, inquiry: Inquiry) -> InboundMessage | None:
    return session.execute(
        select(InboundMessage)
        .where(InboundMessage.inquiry_id == inquiry.id)
        .order_by(InboundMessage.received_at)
    ).scalars().first()


def send_clarification(session: Session, clarification: Clarification) -> OutboundMessage:
    """Caller guarantees status == approved (the human gate already
    happened). One transaction: outbound row + status + state move."""
    inquiry = session.get(Inquiry, clarification.inquiry_id)
    # lock, then judge against the database's truth: a customer reply
    # resuming extraction concurrently waits for this send (and then
    # closes the round as answered) instead of racing past the check
    session.flush()
    session.refresh(inquiry, with_for_update=True)
    reason = stale_reason(session, clarification, inquiry)
    if reason is not None:
        # checked BEFORE SMTP, and by ROUND, not by status alone: an
        # abandoned round used to go out as soon as the inquiry waited
        # again for a different one
        raise ClarificationStale(
            f"inquiry {inquiry.id}: {reason} — the clarification draft "
            f"no longer fits, nothing sent")
    original = _original_message(session, inquiry)
    lang = customer_language(inquiry)
    subject = (f"{REPLY_PREFIX[lang]} {original.subject}"
               if original and original.subject
               else CLARIFICATION_SUBJECT[lang])
    # bounded to the outbound_message column: an inbound subject at
    # the 998 limit plus "AW: " overflowed AFTER SMTP delivery
    subject = subject[:998]
    body = _with_signature(clarification.draft_email or "", lang)
    msg = _deliver(inquiry.sender_email, subject, body,
                   in_reply_to=(original.message_id_header
                                if original else None),
                   kind="clarification", inquiry_id=inquiry.id,
                   force_sink=sink_only(inquiry))

    outbound = OutboundMessage(
        inquiry_id=inquiry.id, clarification_id=clarification.id,
        recipient=inquiry.sender_email, subject=subject, body_text=body,
        message_id_header=msg["Message-ID"],
        in_reply_to_header=msg.get("In-Reply-To"),
        sent_at=datetime.now(timezone.utc),
    )
    session.add(outbound)
    clarification.status = "sent"
    clarification.sent_at = outbound.sent_at
    if inquiry.status != S.AWAITING_CLARIFICATION.value:
        transition(session, inquiry, S.AWAITING_CLARIFICATION,
                   actor="worker:drafting",
                   detail={"clarification_round": clarification.round_no,
                           "outbound_message_id": msg["Message-ID"]})
    # else: a reviewer-initiated round — the reviewer's own transition
    # already moved the inquiry here when they asked; only the mail is
    # new (outbound_message + clarification.sent_at record it)
    return outbound


def send_quote_email(session: Session, inquiry: Inquiry, subject: str,
                     body: str,
                     attachment: tuple[str, bytes, str] | None = None,
                     kind: str = "quote") -> OutboundMessage:
    """Send quote or follow-up mail threaded onto the customer's original.
    Caller owns state moves."""
    original = _original_message(session, inquiry)
    subject = subject[:998]
    body = _with_signature(body, customer_language(inquiry))
    msg = _deliver(inquiry.sender_email, subject, body,
                   in_reply_to=(original.message_id_header
                                if original else None),
                   attachment=attachment, kind=kind, inquiry_id=inquiry.id,
                   force_sink=sink_only(inquiry))
    outbound = OutboundMessage(
        inquiry_id=inquiry.id, recipient=inquiry.sender_email,
        subject=subject, body_text=body,
        message_id_header=msg["Message-ID"],
        in_reply_to_header=msg.get("In-Reply-To"),
        sent_at=datetime.now(timezone.utc),
    )
    session.add(outbound)
    return outbound


def send_magic_link(to: str, link: str) -> None:
    """Login mail. Deliberately NO outbound_message row — it belongs to no
    inquiry and holds no customer content."""
    _deliver(
        to, "Ihr Anmelde-Link",
        "Guten Tag,\n\n"
        f"hier ist Ihr Anmelde-Link für die Angebotsprüfung:\n\n{link}\n\n"
        f"Der Link ist {settings.magic_link_minutes} Minuten gültig. "
        "Falls Sie ihn nicht angefordert haben, ignorieren Sie diese E-Mail.",
        internal=True, kind="login",
    )


INTERNAL_FOOTER = ("\n\n—\nAutomatische interne Benachrichtigung der "
                   "Angebotsprüfung. Bitte nicht auf diese Mail antworten.")


def internal_addresses() -> set[str]:
    """The staff an internal notification may go to: the reviewer
    allowlist plus the configured escalation address."""
    addresses = set(settings.reviewer_allowlist)
    if settings.escalation_email.strip():
        addresses.add(settings.escalation_email.strip().lower())
    return addresses


def send_internal_email(to: str, subject: str, body: str, *,
                        kind: str = "internal", inquiry_id=None,
                        force_sink: bool = False) -> EmailMessage:
    """Staff-only notification (follow-up reminder / escalation). Refuses
    any address outside internal_addresses() — the structural half of
    "internal mail never goes to the customer". Deliberately NOT threaded
    onto the customer conversation and NO outbound_message row: that
    table drives reply routing, and a staff reply must never read as a
    customer answer. Auto-Submitted marks it machine-sent (RFC 3834)."""
    if (to or "").strip().lower() not in internal_addresses():
        raise InternalRecipientRefused(
            f"{to!r} is not a configured staff address")
    return _deliver(to.strip(), subject[:998], body + INTERNAL_FOOTER,
                    extra_headers={"Auto-Submitted": "auto-generated"},
                    internal=True, kind=kind, inquiry_id=inquiry_id,
                    force_sink=force_sink)
