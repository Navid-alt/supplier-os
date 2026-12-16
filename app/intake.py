"""Intake ingestion core: one raw email in, exactly one correct database
outcome out. Source-agnostic — the IMAP poller, the dev CLI and (later) the
MS Graph adapter all feed this same function.

Guarantees:
  - Idempotent on Message-ID: a twice-delivered email can never become two
    inquiries (graceful check here, unique constraint as hard backstop).
  - The untouched original (.eml + attachments) is archived to the raw
    store before anything interprets it — audit trail and reprocessing
    insurance.
  - Replies (threading headers pointing at a known message) attach to the
    existing inquiry instead of creating a new one. The strong anchor —
    Message-IDs of mail WE send — arrives with Session 3's outbound path.
  - Manual-forward duplicates (new Message-ID, same content) are FLAGGED,
    never suppressed: the inquiry is still created, carrying the suspicion
    evidence in its genesis event. A false flag costs the reviewer two
    seconds; silent suppression could eat a real inquiry.
  - Everything gets ingested. Spam rejection is a human call until the
    classify task exists with eval scores.
  - One front door for every channel (M1, 2026-09-25): mail, the
    reviewer capture upload (phone notes, WhatsApp screenshots — built
    into an RFC822 message by app.capture) and internal forwards all
    land here. The genesis event records HOW the inquiry arrived
    (channel, captured_by, forwarded_by), its language, the customer
    match basis and every flag the reviewer must see.
  - Internal forwards (settings.internal_domains): the ORIGINAL sender
    from the forward block becomes the inquiry's sender — customer
    match and every reply target. The inbound row keeps the true
    envelope sender. No parseable original = the forwarder stays and
    the inquiry is flagged, never bound to a guessed customer.
  - Customer matching: exact contact address first, then the company
    domain — never a freemail or internal domain, never a domain that
    names more than one customer (flag instead).

No schema beyond migration #001: attachment hashes live inside the
attachments JSONB, duplicate comparison recomputes fingerprints over the
few recent same-sender rows (trivial at tens of inquiries/day).
"""

import email
import email.policy
import email.utils
import hashlib
import html as html_lib
import re
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy import func, or_, select

from app.config import settings
from app.language import detect_language
from app.models import (
    STAFF_REPLY_CHANNEL,
    Clarification,
    Customer,
    CustomerContact,
    CustomerDomain,
    InboundMessage,
    Inquiry,
    InquiryEvent,
    OutboundMessage,
)
from app.state_machine import S, create_inquiry, transition

ATTACHMENT_SIZE_CAP = 25 * 1024 * 1024  # bytes; bigger = noted, not stored

# the capture path's From when the reviewer knows no address: RFC 2606
# reserves .invalid, so this can never be delivered to by accident
CAPTURE_PLACEHOLDER = "erfasst@capture.invalid"

# Freemail providers relevant in DACH (+ the global big ones). A domain
# here names a PROVIDER, not a company: it must never domain-match a
# customer (every gmx.at sender would inherit one customer's Stammrabatt)
# and never scope duplicate suspicion to "everyone at gmx.at".
FREEMAIL_DOMAINS = frozenset({
    "gmx.at", "gmx.de", "gmx.net", "gmx.ch", "gmx.com", "gmx.info",
    "web.de", "t-online.de", "freenet.de", "arcor.de", "posteo.de",
    "posteo.at", "mailbox.org", "online.de", "email.de", "mail.de",
    "kabelmail.de", "vodafone.de", "1und1.de", "ionos.de",
    "gmail.com", "googlemail.com",
    "outlook.com", "outlook.de", "outlook.at", "hotmail.com",
    "hotmail.de", "hotmail.at", "live.com", "live.de", "live.at",
    "msn.com",
    "yahoo.com", "yahoo.de", "yahoo.at", "ymail.com", "rocketmail.com",
    "icloud.com", "me.com", "mac.com", "aol.com", "aol.de",
    "protonmail.com", "protonmail.ch", "proton.me", "pm.me", "tutanota.com",
    "tutanota.de", "tuta.io", "zoho.com", "yandex.com", "mail.ru",
    "aon.at", "a1.net", "chello.at", "tele2.at", "drei.at", "kabsi.at",
    "utanet.at", "inode.at", "liwest.at", "sbg.at", "tmo.at", "gmail.at",
    "bluewin.ch", "sunrise.ch", "hispeed.ch", "swissonline.ch",
    "bluemail.ch",
})
FINGERPRINT_WINDOW_DAYS = 14
SUBJECT_WINDOW_DAYS = 7
MIN_BODY_LEN_FOR_FINGERPRINT = 20  # "Bitte Angebot" alone must not collide

_SUBJECT_PREFIX_RE = re.compile(
    r"^\s*(?:(?:aw|re|fw|fwd|wg|antw)\s*:\s*)+", re.I)
_TAG_RE = re.compile(r"<[^>]+>")


def _strip_blocks(html: str) -> str:
    """Drop <script>/<style> blocks in ONE linear pass. The regex this
    replaces (r"<(script|style)\\b.*?</\\1>") backtracked quadratically on
    UNCLOSED blocks — n opening tags each rescanned to end-of-string, so
    a crafted mail to the public intake address pinned the worker for its
    whole job timeout, three retries long. Unclosed blocks swallow to the
    end, which is what browsers do with them too."""
    low = html.lower()
    out, pos = [], 0
    while True:
        starts = [i for i in (low.find("<script", pos), low.find("<style", pos))
                  if i != -1]
        if not starts:
            out.append(html[pos:])
            return "".join(out)
        start = min(starts)
        tag = "script" if low.startswith("<script", start) else "style"
        out.append(html[pos:start])
        close = low.find(f"</{tag}", start)
        if close == -1:
            return "".join(out)          # unclosed: swallow to the end
        end = low.find(">", close)
        pos = (end + 1) if end != -1 else len(html)


# the original sender inside a forward block: Outlook ("Von: Name
# <a@b>" / "From: Name [mailto:a@b]"), Gmail ("---------- Forwarded
# message --------- / From:"), Apple Mail, Thunderbird (tab after the
# label), quoted levels ("> > Von:") and rich-text leftovers ("*From:*").
# Every repetition is BOUNDED: the unbounded '.*?([\w.+-]+@...' it
# replaces backtracked quadratically on a long '@'-less 'From:' line — a
# crafted mail to the public intake address (the _strip_blocks lesson).
_FORWARD_ORIGIN_RE = re.compile(
    r"^[ \t>]{0,40}\*{0,2}(?:von|from)"
    r"(?:\*{0,2}[ \t]{0,8}:|[ \t]{0,8}:[ \t]{0,8}\*{0,2})"
    r"[^\n]{0,300}?([\w.+-]{1,64}@[\w-]{1,63}(?:\.[\w-]{1,63}){1,8})",
    re.I | re.M)
# evidence that a mail IS a forward even when no original address parses
_FORWARD_SUBJECT_RE = re.compile(r"^\s*(?:(?:aw|re|antw)\s*:\s*)*"
                                 r"(?:wg|fw|fwd)\s*:", re.I)
_FORWARD_MARKER_RE = re.compile(
    r"weitergeleitete nachricht|forwarded message|original message|"
    r"ursprüngliche nachricht|urspruengliche nachricht|"
    r"anfang der weitergeleiteten|begin forwarded message|"
    r"^[ \t>]*\*{0,2}(?:von|from)\*{0,2}[ \t]*:", re.I | re.M)

FLAG_NO_SENDER = ("Kein E-Mail-Absender — Rückfragen und Angebot "
                  "telefonisch bzw. manuell klären")
FLAG_FORWARD_NO_ORIGIN = ("Interne Weiterleitung ohne erkennbaren "
                          "Original-Absender — Kunde manuell zuordnen")
FLAG_INTERNAL_SENDER = ("Absender ist intern (keine Weiterleitung "
                        "erkannt) — Kunde manuell zuordnen")


@dataclass
class ParsedMail:
    message_id: str | None
    sender_email: str | None
    subject: str | None
    body_text: str
    references: list[str]
    attachments: list[tuple[str, str, bytes]]  # (name, mime, payload)
    auto_submitted: bool = False  # bounce / out-of-office / robot mail


@dataclass
class IngestResult:
    status: str                    # created | attached | duplicate
    #                                | staff_reply (recorded, no inquiry)
    #                                | own_mail (our own notification
    #                                  back in the inbox; recorded, no
    #                                  inquiry)
    inquiry_id: uuid.UUID | None
    message_id: str | None
    suspects: list[dict] = field(default_factory=list)
    resumed: bool = False          # reply closed a clarification -> re-extract


# ------------------------------------------------------------------ parsing

def _html_to_text(html: str) -> str:
    text = _strip_blocks(html)
    text = _TAG_RE.sub(" ", text)
    return html_lib.unescape(text)


def _content(part):
    """part.get_content() but never fatal on the charset label.

    Real German mailers declare charset="", "unknown-8bit", "cp-850" and
    other labels Python has no codec for, and get_content() raises
    LookupError on all of them. That exception used to escape parse_eml
    and abort the whole intake batch, so ONE malformed mail blocked the
    front door. Decode by falling back instead: the mail always lands,
    mojibake at worst, and nothing is silently dropped."""
    try:
        return part.get_content()
    except (LookupError, UnicodeDecodeError, UnicodeError):
        payload = part.get_payload(decode=True)
        if payload is None:
            return ""
        if isinstance(payload, str):
            return payload
        for codec in ("utf-8", "cp1252"):
            try:
                return payload.decode(codec)
            except UnicodeDecodeError:
                continue
        return payload.decode("utf-8", errors="replace")


def attachment_bytes(part) -> bytes:
    """The attachment's ORIGINAL bytes (transfer encoding undone, nothing
    else). get_content() decodes text/* parts with their declared charset
    — ASCII when none is declared — so a cp1252 CSV without a charset
    parameter lost every umlaut to U+FFFD before the parser (which sniffs
    the encoding itself) ever saw it. Nested messages serialize whole."""
    if part.get_content_maintype() == "message" or part.is_multipart():
        payload = _content(part)
        if isinstance(payload, str):
            return payload.encode("utf-8", errors="replace")
        return bytes(payload)
    payload = part.get_payload(decode=True)
    return payload if isinstance(payload, bytes) else b""


def parse_eml(raw: bytes) -> ParsedMail:
    msg = email.message_from_bytes(raw, policy=email.policy.default)

    body = ""
    part = msg.get_body(preferencelist=("plain",))
    if part is not None:
        body = _content(part)
    else:
        part = msg.get_body(preferencelist=("html",))
        if part is not None:
            body = _html_to_text(_content(part))

    attachments = [
        (
            att.get_filename() or "attachment",
            att.get_content_type(),
            attachment_bytes(att),
        )
        for att in msg.iter_attachments()
    ]

    references = msg.get("References", "").split()
    in_reply_to = msg.get("In-Reply-To", "").strip()
    if in_reply_to and in_reply_to not in references:
        references.append(in_reply_to)

    sender = email.utils.parseaddr(msg.get("From", ""))[1] or None
    # Bounces and autoresponders must never count as the customer speaking:
    # a bounce "answering" a clarification or an Abwesenheitsnotiz killing
    # a follow-up chain would both be silent lies.
    auto = (
        (msg.get("Auto-Submitted", "no").strip().lower() not in ("", "no"))
        or msg.get("Precedence", "").strip().lower() in ("bulk", "junk",
                                                         "auto_reply")
        or "mailer-daemon" in (sender or "").lower()
        or (sender or "").lower().startswith("postmaster@")
        or msg.get_content_type() == "multipart/report"
    )
    # bounded to the column widths at the door: a folded header unfolds
    # to arbitrary length, and one oversize Subject/Message-ID aborted the
    # INSERT after parsing succeeded -- the mail then failed identically on
    # every poll, a permanent per-message failure in the registry.
    return ParsedMail(
        message_id=(msg.get("Message-ID") or "").strip()[:998] or None,
        sender_email=sender[:255] if sender else None,
        subject=str(msg.get("Subject"))[:998] if msg.get("Subject") else None,
        body_text=body,
        references=references,
        attachments=attachments,
        auto_submitted=auto,
    )


# --------------------------------------------------------- duplicate signals

def normalize_subject(subject: str | None) -> str:
    return " ".join(_SUBJECT_PREFIX_RE.sub("", subject or "").lower().split())


def _norm_body(text: str | None) -> str:
    return " ".join((text or "").lower().split())


def content_fingerprint(body_text: str | None,
                        attachment_hashes: list[str]) -> str:
    h = hashlib.sha256()
    h.update(_norm_body(body_text).encode("utf-8"))
    for ah in sorted(attachment_hashes):
        h.update(ah.encode("ascii"))
    return h.hexdigest()


def forward_origins(body_text: str, own_sender: str | None) -> list[str]:
    """Every quoted forward-block sender, in body order (the newest
    forward first), de-duplicated, own address excluded."""
    own = (own_sender or "").lower()
    out = []
    for m in _FORWARD_ORIGIN_RE.finditer(body_text or ""):
        addr = m.group(1).lower().rstrip(".")
        if addr != own and addr not in out:
            out.append(addr)
    return out


def forward_origin(body_text: str, own_sender: str | None) -> str | None:
    """Original sender parsed out of a quoted forward block, if any."""
    origins = forward_origins(body_text, own_sender)
    return origins[0] if origins else None


# ------------------------------------------------------------- addresses

def address_domain(address: str | None) -> str:
    if not address or "@" not in address:
        return ""
    return address.rsplit("@", 1)[1].strip().lower().rstrip(".")


def is_freemail(domain: str) -> bool:
    return domain in FREEMAIL_DOMAINS \
        or domain in settings.freemail_domain_extra_list


def is_internal(address: str | None) -> bool:
    """One of the wholesaler's own domains (subdomains included:
    verkauf.firma.at is as internal as firma.at)."""
    domain = address_domain(address)
    return bool(domain) and any(
        domain == own or domain.endswith("." + own)
        for own in settings.internal_domain_list)


def unmailable_reason(address: str | None) -> str | None:
    """Why the system must NOT mail this inquiry's sender, or None.
    No address, the capture placeholder / any RFC 2606 .invalid address,
    or our own staff (a clarification to the forwarding colleague asks
    the wrong person)."""
    domain = address_domain(address)
    if not domain:
        return "kein E-Mail-Absender"
    if domain == "invalid" or domain.endswith(".invalid"):
        return "kein E-Mail-Absender"
    if is_internal(address):
        return f"Absender {address} ist intern"
    return None


def _rfc822_senders(mail: "ParsedMail") -> list[str]:
    """From addresses of mails forwarded AS ATTACHMENT (Outlook 'als
    Anlage weiterleiten' — the body then carries no forward block)."""
    out = []
    for _, mime, payload in mail.attachments:
        if mime != "message/rfc822":
            continue
        try:
            inner = email.message_from_bytes(payload,
                                             policy=email.policy.default)
            sender = email.utils.parseaddr(inner.get("From", ""))[1]
        except Exception:                 # malformed nested mail: no origin
            continue
        if sender:
            out.append(sender.lower())
    return out


def resolve_forward(mail: "ParsedMail") -> tuple[str | None, str | None, bool]:
    """For a mail from an INTERNAL sender: (original sender, where it was
    found 'text'|'anhang', looks-like-a-forward). The first candidate that
    is neither internal nor unmailable wins — a colleague-to-colleague
    chain puts the customer below the colleagues."""
    for source, candidates in (
            ("text", forward_origins(mail.body_text, mail.sender_email)),
            ("anhang", _rfc822_senders(mail))):
        for address in candidates:
            if unmailable_reason(address) is None:
                return address, source, True
    looks_forwarded = bool(
        _FORWARD_SUBJECT_RE.match(mail.subject or "")
        or _FORWARD_MARKER_RE.search(mail.body_text or "")
        or any(mime == "message/rfc822" for _, mime, _ in mail.attachments))
    return None, None, looks_forwarded


def _att_hashes(message: InboundMessage) -> list[str]:
    return [a["sha256"] for a in (message.attachments or [])
            if a.get("sha256")]


def same_sender(column, address: str | None):
    """SQL filter: `column` holds 'the same sender' as `address`, or None
    when there is no address to compare. A company domain is the
    customer; a freemail or internal domain is NOT — two unrelated gmx.at
    customers both writing 'Anfrage' within a week were flagged as
    duplicates of each other. Those compare by the exact address.
    endswith() with autoescape: a forged domain full of '%'/'_' stays
    literal (an ilike pattern would not)."""
    address = (address or "").strip().lower()
    domain = address_domain(address)
    if not domain:
        return None
    if is_freemail(domain) or is_internal(address):
        return func.lower(column) == address
    return func.lower(column).endswith("@" + domain, autoescape=True)


def _peer_filter(address: str | None):
    """Which earlier mails count as 'the same sender' for suspicion
    (same_sender semantics). Both the inbound row's envelope sender and
    the inquiry's (forward-resolved) sender are consulted, so an
    employee's forward is compared with the customer's own direct mail."""
    inbound = same_sender(InboundMessage.sender_email, address)
    if inbound is None:
        return None
    return or_(inbound, same_sender(Inquiry.sender_email, address))


def find_duplicate_suspects(session, mail: ParsedMail,
                            attachment_hashes: list[str],
                            sender: str | None = None) -> list[dict]:
    """Layers 1+2: content fingerprint (strong), forward-block origin
    (medium), normalized subject (weak) — vs. recent messages from the same
    sender or domain. Evidence only; never suppression. `sender` is the
    inquiry's effective sender (the original one for internal forwards)."""
    peers = _peer_filter(sender if sender is not None else mail.sender_email)
    if peers is None:
        return []
    since = datetime.now(timezone.utc) - timedelta(days=FINGERPRINT_WINDOW_DAYS)
    rows = session.execute(
        select(InboundMessage, Inquiry)
        .join(Inquiry, InboundMessage.inquiry_id == Inquiry.id)
        .where(InboundMessage.received_at >= since, peers)
    ).all()
    if not rows:
        return []

    fingerprintable = (len(_norm_body(mail.body_text))
                       >= MIN_BODY_LEN_FOR_FINGERPRINT
                       or bool(attachment_hashes))
    own_fp = content_fingerprint(mail.body_text, attachment_hashes)
    own_subject = normalize_subject(mail.subject)
    own_origin = forward_origin(mail.body_text, mail.sender_email)
    subject_since = (datetime.now(timezone.utc)
                     - timedelta(days=SUBJECT_WINDOW_DAYS))

    suspects: dict[uuid.UUID, set[str]] = {}
    for message, inquiry in rows:
        signals = set()
        if fingerprintable and content_fingerprint(
                message.body_text, _att_hashes(message)) == own_fp:
            signals.add("content_fingerprint")
        if own_origin and forward_origin(
                message.body_text or "", message.sender_email) == own_origin:
            signals.add("forward_block_origin")
        if (len(own_subject) >= 4
                and message.received_at is not None
                and message.received_at >= subject_since
                and normalize_subject(message.subject) == own_subject):
            signals.add("subject_match")
        if signals:
            suspects.setdefault(inquiry.id, set()).update(signals)

    return [{"inquiry_id": str(iid), "signals": sorted(sigs)}
            for iid, sigs in sorted(suspects.items(), key=lambda x: str(x[0]))]


# ---------------------------------------------------------------- raw store

def _store_raw(raw: bytes, mail: ParsedMail) -> tuple[str, list[dict]]:
    """Archive .eml + attachments; returns (eml_uri, attachments_meta).
    Files are written pre-commit (a committed row without its file would
    be worse); the caller registers them with
    rawstore.discard_unless_committed, so a transaction that never
    commits takes them with it — an orphan is customer content outside
    every purge path, not harmless."""
    from app import rawstore
    base = rawstore.root()
    (base / "eml").mkdir(parents=True, exist_ok=True)
    (base / "att").mkdir(parents=True, exist_ok=True)

    stem = uuid.uuid4().hex
    eml_path = base / "eml" / f"{stem}.eml"
    eml_path.write_bytes(raw)

    meta = []
    for i, (name, mime, payload) in enumerate(mail.attachments):
        entry = {"name": name, "mime": mime, "size": len(payload)}
        if len(payload) > ATTACHMENT_SIZE_CAP:
            entry["skipped"] = "size_cap"
        else:
            safe = re.sub(r"[^\w.\-]", "_", name)[-80:]
            path = base / "att" / f"{stem}_{i}_{safe}"
            path.write_bytes(payload)
            entry["uri"] = rawstore.relativize(path)
            entry["sha256"] = hashlib.sha256(payload).hexdigest()
        meta.append(entry)
    return rawstore.relativize(eml_path), meta


# ---------------------------------------------------------------- ingestion

def _close_answered_clarification(session, inquiry_id, message,
                                  captured_by: str | None = None) -> bool:
    """A reply on an inquiry that is waiting for one closes the open
    clarification round and re-enters extraction (the merge loop). A reply
    on a SENT quote kills the pending follow-up chain — the customer
    spoke, robo-nudging stops. A captured note (the phone answer typed in
    by a reviewer) takes the same path; the reviewer is recorded."""
    inquiry = session.get(Inquiry, inquiry_id)
    if inquiry is None:
        return False
    # lock first: a clarification send in flight either finishes before
    # we read the rounds (and is then closed as answered) or waits
    session.flush()
    session.refresh(inquiry, with_for_update=True)
    if inquiry.status == S.SENT.value:
        from app.followups import REASON_REPLY, cancel_pending
        cancel_pending(session, inquiry, reason=REASON_REPLY)
        return False
    if inquiry.status != S.AWAITING_CLARIFICATION.value:
        return False
    open_round = session.execute(
        select(Clarification)
        .where(Clarification.inquiry_id == inquiry_id,
               Clarification.status == "sent")
        .order_by(Clarification.round_no.desc())
    ).scalars().first()
    if open_round is not None:
        open_round.status = "answered"
        open_round.reply_message_id = message.id
        open_round.closed_at = datetime.now(timezone.utc)
    # the wait ends here: a round still unsent (a reviewer draft not yet
    # approved) is superseded — it used to stay 'draft' and go out once
    # the inquiry waited again for a different round
    from app.clarifications import supersede_unsent
    superseded = supersede_unsent(session, inquiry_id)
    detail: dict[str, Any] = {"clarification_answered": bool(open_round)}
    if superseded:
        detail["clarifications_superseded"] = superseded
    if captured_by:
        detail["captured_by"] = captured_by
    transition(session, inquiry, S.EXTRACTING, actor="worker:intake",
               detail=detail)
    return True


def intake_badges(inquiry: Inquiry, genesis_detail: dict | None,
                  channel: str | None = None) -> dict:
    """The intake facts the Inbox and the review page show, read from
    the genesis event (the one place they are recorded)."""
    detail = genesis_detail or {}
    language = detail.get("language") or {}
    reason = unmailable_reason(inquiry.sender_email)
    return {
        "channel": detail.get("channel") or channel or "email",
        "captured_by": detail.get("captured_by"),
        "forwarded_by": detail.get("forwarded_by"),
        "internal_sender": detail.get("internal_sender"),
        "language": inquiry.language or "de",
        "language_sure": language.get("sure"),
        "customer_match": detail.get("customer_match"),
        "flags": list(detail.get("flags") or []),
        "mailable": reason is None,
        "unmailable_reason": reason,
    }


@dataclass
class CustomerMatch:
    customer: Customer | None = None
    basis: str | None = None      # kontakt | domain
    note: str | None = None       # flag text when the rule refused to pick


def match_customer(session, sender_email: str | None) -> CustomerMatch:
    """Exact contact address first, then the company domain. Refuses —
    returns no customer — for internal and freemail senders, and for a
    domain that names more than one customer (flagged: picking one of
    them would hand a stranger's inquiry that customer's conditions)."""
    address = (sender_email or "").strip().lower()
    domain = address_domain(address)
    if not domain or unmailable_reason(address):
        return CustomerMatch()
    contact = session.execute(
        select(CustomerContact).where(CustomerContact.email == address)
    ).scalars().first()
    if contact is not None:
        return CustomerMatch(session.get(Customer, contact.customer_id),
                             "kontakt")
    if is_freemail(domain):
        return CustomerMatch()
    # EXACT match, case-folded — NOT ilike(domain): a domain is compared
    # for equality, and ILIKE reads '%' and '_' in the string as
    # wildcards. A forged "From: attacker@%" made the domain '%', matched
    # EVERY customer, and linked the fake inquiry to a real one (its
    # Stammrabatt, its identity). Domains never legitimately contain
    # those characters, so there is nothing to escape — just don't treat
    # the value as a pattern.
    ids = set(session.execute(
        select(CustomerDomain.customer_id)
        .where(CustomerDomain.domain == domain)).scalars())
    ids |= set(session.execute(
        select(Customer.id).where(
            func.lower(Customer.default_email_domain) == domain)).scalars())
    if len(ids) == 1:
        return CustomerMatch(session.get(Customer, ids.pop()), "domain")
    if len(ids) > 1:
        return CustomerMatch(note=(
            f"Absender-Domain {domain} ist {len(ids)} Kunden zugeordnet — "
            f"Kunde manuell zuordnen"))
    return CustomerMatch()


def _match_customer(session, sender_email: str | None):
    return match_customer(session, sender_email).customer


def _flag_unhandled_reply(session, inquiry_id, message,
                          captured_by: str | None = None) -> None:
    """Append-only evidence that a customer reply arrived which no stage
    picked up. NOT a state change (the inquiry's status is legitimately
    where it is) — an audit row the reviewer can see."""
    inquiry = session.get(Inquiry, inquiry_id)
    if inquiry is None:
        return
    what = ("Notiz erfasst" if captured_by else "Kundenantwort eingegangen")
    detail = {"unhandled_reply": True,
              "inbound_message_id": str(message.id),
              "message_id_header": message.message_id_header,
              "note": (f"{what}, aber der Vorgang ist "
                       f"im Status {inquiry.status} — keine automatische "
                       "Verarbeitung; bitte manuell prüfen")}
    if captured_by:
        detail["captured_by"] = captured_by
    session.add(InquiryEvent(
        inquiry_id=inquiry.id,
        from_state=inquiry.status,
        to_state=inquiry.status,
        actor="worker:intake",
        detail=detail))


@dataclass
class Birth:
    sender: str | None
    customer: Customer | None
    language: str
    detail: dict


def _birth(session, mail: ParsedMail, *, channel: str,
           captured_by: str | None) -> Birth:
    """Everything a NEW inquiry is born with: the effective sender, the
    customer, the language, and the genesis detail — how it arrived, who
    forwarded/captured it, the match basis, and the German flags the
    reviewer must see. Pure evidence: nothing here suppresses."""
    detail: dict = {}
    flags: list[str] = []
    if channel != "email":
        detail["channel"] = channel
    if captured_by:
        detail["captured_by"] = captured_by

    sender = mail.sender_email
    if sender and is_internal(sender):
        origin, source, looks_forwarded = resolve_forward(mail)
        if origin is not None:
            detail["forwarded_by"] = sender.lower()
            detail["forward_origin_source"] = source
            sender = origin
        else:
            # the forwarder stays the sender — flagged, never bound to a
            # guessed customer; gap_check parks it for a phone call
            detail["internal_sender"] = sender.lower()
            flags.append(FLAG_FORWARD_NO_ORIGIN if looks_forwarded
                         else FLAG_INTERNAL_SENDER)
    elif sender is None and captured_by:
        # a reviewer pasting a customer's mail into the capture form is
        # an internal forward by other means: an explicit 'Von:' header
        # line names the sender (a name in prose never does)
        origin, source, _ = resolve_forward(mail)
        if origin is not None:
            detail["forward_origin_source"] = source
            sender = origin
        else:
            flags.append(FLAG_NO_SENDER)
    elif unmailable_reason(sender):
        flags.append(FLAG_NO_SENDER)

    guess = detect_language(
        "\n\n".join(p for p in (mail.subject, mail.body_text) if p))
    detail["language"] = guess.as_detail()
    if guess.flag:
        flags.append(guess.flag)

    match = match_customer(session, sender)
    if match.customer is not None:
        detail["customer_match"] = match.basis
    if match.note:
        flags.append(match.note)
    if flags:
        detail["flags"] = flags
    return Birth(sender, match.customer, guess.code, detail)


def _answers_staff_mail(session, references: list[str]) -> bool:
    from app.mailer import is_internal_message_id
    if any(is_internal_message_id(ref) for ref in references):
        return True
    return session.execute(
        select(InboundMessage.id)
        .where(InboundMessage.message_id_header.in_(references),
               InboundMessage.channel == STAFF_REPLY_CHANNEL)
        .limit(1)).first() is not None


def _staff_mail_inquiry(session, message_ids: list):
    """The inquiry a staff reply (or our own notification back in the
    inbox) is about: the nearest tagged internal Message-ID that names an
    existing inquiry, else what an already recorded staff reply up the
    thread was about. None when nothing says (a magic link, a notice
    sent before ids were tagged)."""
    from app.mailer import internal_message_inquiry
    for message_id in message_ids:
        inquiry_id = internal_message_inquiry(message_id)
        if inquiry_id is not None and session.get(Inquiry, inquiry_id):
            return inquiry_id
    return session.execute(
        select(InboundMessage.about_inquiry_id)
        .where(InboundMessage.message_id_header.in_(message_ids),
               InboundMessage.channel == STAFF_REPLY_CHANNEL,
               InboundMessage.about_inquiry_id.is_not(None))
        .limit(1)).scalar()


def _route_reply(session, mail: ParsedMail, message: InboundMessage,
                 captured_by: str | None) -> IngestResult | None:
    """If `mail.references` matches an existing outbound or inbound thread,
    attach `message` to that inquiry and close any open clarification round
    (or flag an unhandled reply). Returns None if not a reply to any known
    inquiry."""
    if not mail.references:
        return None
    target_inquiry_id = None
    ours = session.execute(
        select(OutboundMessage)
        .where(OutboundMessage.message_id_header.in_(mail.references))
    ).scalars().first()
    if ours is not None:
        target_inquiry_id = ours.inquiry_id
    else:
        parent = session.execute(
            select(InboundMessage)
            .where(InboundMessage.message_id_header.in_(mail.references))
        ).scalars().first()
        if parent is not None:
            target_inquiry_id = parent.inquiry_id
    if target_inquiry_id is None:
        return None

    message.inquiry_id = target_inquiry_id
    session.add(message)
    session.flush()
    resumed = False
    if not mail.auto_submitted:   # robots don't answer questions
        resumed = _close_answered_clarification(
            session, target_inquiry_id, message, captured_by)
    if not resumed and not mail.auto_submitted:
        # Customer spoke while the pipeline will not act by itself: record
        # an evidence event so a human always sees it (flag-never-drop).
        _flag_unhandled_reply(session, target_inquiry_id, message, captured_by)
    return IngestResult("attached", target_inquiry_id,
                        mail.message_id, resumed=resumed)


def ingest_eml(session, raw: bytes, *, channel: str = "email",
               captured_by: str | None = None) -> IngestResult:
    """The core. Caller owns the commit (one transaction per email).
    `channel`/`captured_by` come from the AUTHENTICATED caller (the
    capture route), never from headers — a mail cannot claim to be an
    internal capture."""
    mail = parse_eml(raw)
    if unmailable_reason(mail.sender_email) == "kein E-Mail-Absender":
        # the capture placeholder / any .invalid address is not a person:
        # stored as no sender, so it can't scope duplicate suspicion
        mail.sender_email = None

    # 0) idempotency — have we seen this exact message?
    if mail.message_id:
        existing = session.execute(
            select(InboundMessage)
            .where(InboundMessage.message_id_header == mail.message_id)
        ).scalars().first()
        if existing:
            return IngestResult("duplicate", existing.inquiry_id,
                                mail.message_id)

    eml_uri, attachments_meta = _store_raw(raw, mail)
    from app import rawstore
    rawstore.discard_unless_committed(
        session, eml_uri, *(a.get("uri") for a in attachments_meta))
    att_hashes = [a["sha256"] for a in attachments_meta if a.get("sha256")]

    message = InboundMessage(
        channel=channel,
        sender_email=mail.sender_email,
        subject=mail.subject,
        body_text=mail.body_text,
        raw_uri=eml_uri,
        attachments=attachments_meta,
        message_id_header=mail.message_id,
        in_reply_to_header=mail.references[-1] if mail.references else None,
    )

    # 0b) own internal notifications or staff replies to them: record
    # without creating a customer inquiry (visible at GET /ops/staff-replies)
    from app.mailer import is_internal_message_id
    own_mail = is_internal_message_id(mail.message_id)
    if own_mail or (mail.references
                    and _answers_staff_mail(session, mail.references)):
        message.channel = STAFF_REPLY_CHANNEL
        message.about_inquiry_id = _staff_mail_inquiry(session, [
            m for m in ([mail.message_id] if own_mail else [])
            + list(reversed(mail.references or [])) if m])
        session.add(message)
        session.flush()
        return IngestResult("own_mail" if own_mail else "staff_reply", None,
                            mail.message_id)

    # 1) reply? attach to the inquiry the thread points at.
    reply_result = _route_reply(session, mail, message, captured_by)
    if reply_result is not None:
        return reply_result

    # 2) new inquiry — with duplicate suspicion evidence on its birth event
    birth = _birth(session, mail, channel=channel, captured_by=captured_by)
    suspects = find_duplicate_suspects(session, mail, att_hashes,
                                       sender=birth.sender)
    if suspects:
        birth.detail["duplicate_suspects"] = suspects
    inquiry = create_inquiry(
        session,
        actor="worker:intake",
        sender_email=birth.sender,
        customer_id=birth.customer.id if birth.customer else None,
        first_message=message,
        detail=birth.detail,
        language=birth.language,
    )
    session.flush()
    return IngestResult("created", inquiry.id, mail.message_id, suspects)
