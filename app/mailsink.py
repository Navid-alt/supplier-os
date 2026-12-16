"""Mail sink: every mail the app would hand to SMTP is written as a
complete RFC822 .eml into one directory INSTEAD of being sent.

Used by the demo instance (MAIL_SINK_DIR set), by shadow operation
(SHADOW_MODE forces it — no mail can leave even with SMTP_HOST set) and
for Diagnose samples (always sunk, whatever the box is configured for).
The callers cannot tell the difference: the sink write IS the
handover, so the committed 'sending' claim -> sent semantics of the
workers stay exactly as they are. The write is atomic (temp file, then
rename): a failure leaves no file behind, which is what lets the mailer
report it as "nothing was handed over" (MailerConnectFailed) and release
the claim safely.

Files: <UTC timestamp>_<kind>_<message-id>.eml under the sink directory
(relative MAIL_SINK_DIR = under RAW_STORE_PATH, like every raw ref). The
kind and the inquiry travel as X-Sink-* headers inside the file, so the
outbox listing and the DSGVO purge need no database table of their own.

Login mails are written too (a demo box without SMTP can still log in
from the file) but are NEVER served through the API: the link inside is
a live credential of another reviewer."""

import email.policy
import email.utils
import logging
import os
import re
import uuid
from contextlib import suppress
from datetime import datetime, timezone
from email import message_from_bytes
from email.parser import BytesHeaderParser
from pathlib import Path

from app import rawstore
from app.config import settings

DEFAULT_DIR = "outbox"
FALLBACK_FROM = "angebote@outbox.invalid"
KIND_HEADER = "X-Sink-Kind"
INQUIRY_HEADER = "X-Sink-Inquiry"
KINDS = ("clarification", "quote", "followup", "reminder", "escalation",
         "internal", "login", "mail")
# a live magic link: on disk for the operator, never over the API
HIDDEN_KINDS = frozenset({"login"})
_STAMP_FORMAT = "%Y%m%dT%H%M%S%fZ"
_NAME_RE = re.compile(r"^(\d{8}T\d{12}Z)_([a-z]+)_([A-Za-z0-9._-]{1,160})\.eml$")


def _resolve(configured: str) -> Path:
    # rooted in ANY convention (drive letter, container '/data/…') is
    # taken as-is; everything else lives under the raw store
    if rawstore._is_rooted(configured):
        return Path(configured)
    return rawstore.root() / configured


def sink_dir(force: bool = False) -> Path | None:
    """The directory mail goes to, or None when mail goes to SMTP.
    SHADOW_MODE (and force) turn the sink on even without MAIL_SINK_DIR
    — the default directory then. Nothing here looks at SMTP_HOST: in
    shadow operation a configured SMTP account is simply never used."""
    configured = (settings.mail_sink_dir or "").strip()
    if not configured:
        if not (settings.shadow_mode or force):
            return None
        configured = DEFAULT_DIR
    return _resolve(configured)


def active() -> bool:
    return sink_dir() is not None


def candidate_dirs() -> list[Path]:
    """Every directory sunk mail may sit in — the configured one AND the
    default (forced mail lands there even after MAIL_SINK_DIR changed).
    The DSGVO scrub walks all of them."""
    dirs = [_resolve(DEFAULT_DIR)]
    configured = (settings.mail_sink_dir or "").strip()
    if configured:
        path = _resolve(configured)
        if path not in dirs:
            dirs.append(path)
    return dirs


def sender_address() -> str:
    return (settings.mail_sink_from.strip() or settings.smtp_user
            or settings.imap_user or FALLBACK_FROM)


def _safe(message_id: str | None) -> str:
    raw = (message_id or uuid.uuid4().hex).strip().strip("<>")
    return (re.sub(r"[^A-Za-z0-9._-]", "_", raw)[:160]
            or uuid.uuid4().hex)


def write(msg, *, kind: str, inquiry_id=None, force: bool = False,
          now: datetime | None = None) -> Path:
    """Write one message; returns its path. Raises OSError with NO file
    left behind when anything fails."""
    directory = sink_dir(force=force)
    if directory is None:
        raise RuntimeError("mail sink is not active")
    if kind not in KINDS:
        raise ValueError(f"unknown mail kind {kind!r}")
    now = now or datetime.now(timezone.utc)
    if msg["Date"] is None:
        msg["Date"] = email.utils.format_datetime(now)
    del msg[KIND_HEADER]
    del msg[INQUIRY_HEADER]
    msg[KIND_HEADER] = kind
    if inquiry_id is not None:
        msg[INQUIRY_HEADER] = str(inquiry_id)
    name = f"{now.strftime(_STAMP_FORMAT)}_{kind}_{_safe(msg['Message-ID'])}.eml"
    data = msg.as_bytes(policy=email.policy.SMTP)

    directory.mkdir(parents=True, exist_ok=True)
    final = directory / name
    tmp = directory / f".{name}.{uuid.uuid4().hex}.tmp"
    try:
        with open(tmp, "xb") as handle:
            handle.write(data)
            handle.flush()
            os.fsync(handle.fileno())
        if final.exists():
            raise FileExistsError(f"{final} exists")
        os.rename(tmp, final)
    except OSError:
        with suppress(OSError):
            tmp.unlink()
        raise
    return final


# ------------------------------------------------------------- reading

def _files(directory: Path) -> list[Path]:
    if not directory.is_dir():
        return []
    return sorted(p for p in directory.iterdir()
                  if p.is_file() and _NAME_RE.match(p.name))


def file_time(path: Path) -> datetime:
    match = _NAME_RE.match(path.name)
    if match:
        try:
            return datetime.strptime(match.group(1), _STAMP_FORMAT) \
                .replace(tzinfo=timezone.utc)
        except ValueError:
            pass
    return datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)


def _headers(path: Path):
    with open(path, "rb") as handle:
        return BytesHeaderParser(policy=email.policy.default).parse(handle)


def _row(path: Path) -> dict:
    headers = _headers(path)
    kind = headers.get(KIND_HEADER) or _NAME_RE.match(path.name).group(2)
    return {"name": path.name,
            "time": file_time(path).isoformat(),
            "kind": str(kind),
            "to": str(headers.get("To") or ""),
            "subject": str(headers.get("Subject") or ""),
            "inquiry_id": (str(headers.get(INQUIRY_HEADER))
                           if headers.get(INQUIRY_HEADER) else None),
            "message_id": str(headers.get("Message-ID") or ""),
            "size": path.stat().st_size}


def list_mails(limit: int = 200) -> list[dict]:
    """Newest first, login mails left out (see module docstring). Reads
    the directory mail is (or would be) sunk to — forced mail (Diagnose
    samples) lands there even while the sink is off."""
    directory = sink_dir(force=True)
    rows = []
    for path in reversed(_files(directory) if directory else []):
        try:
            row = _row(path)
        except OSError:
            continue                      # deleted under us (scrub)
        if row["kind"] in HIDDEN_KINDS:
            continue
        rows.append(row)
        if len(rows) >= limit:
            break
    return rows


def mail_path(name: str) -> Path | None:
    """The file for a listed name, or None: the name must be a sink file
    name (no separators, no traversal), directly in the sink directory
    list_mails reads, and not a hidden kind."""
    directory = sink_dir(force=True)
    match = _NAME_RE.match(name or "")
    if directory is None or match is None:
        return None
    path = directory / name
    if not path.is_file():
        return None
    try:
        kind = _headers(path).get(KIND_HEADER) or match.group(2)
    except OSError:
        return None
    if str(kind) in HIDDEN_KINDS:
        return None
    return path


def _parsed(path: Path):
    return message_from_bytes(path.read_bytes(), policy=email.policy.default)


def view(path: Path) -> dict:
    """Headers, the plain-text part, and the attachment list."""
    msg = _parsed(path)
    body = msg.get_body(preferencelist=("plain",))
    attachments = [
        {"index": i, "name": part.get_filename() or f"anhang_{i}",
         "mime": part.get_content_type(),
         "size": len(part.get_payload(decode=True) or b"")}
        for i, part in enumerate(msg.iter_attachments())]
    return {**_row(path), "from": str(msg.get("From") or ""),
            "date": str(msg.get("Date") or ""),
            "in_reply_to": str(msg.get("In-Reply-To") or "") or None,
            "text": body.get_content() if body is not None else "",
            "attachments": attachments}


def attachment(path: Path, index: int) -> tuple[str, str, bytes] | None:
    for i, part in enumerate(_parsed(path).iter_attachments()):
        if i == index:
            return (part.get_filename() or f"anhang_{i}",
                    part.get_content_type(),
                    part.get_payload(decode=True) or b"")
    return None


# ------------------------------------------------------------- DSGVO

def _unlink(path: Path) -> bool:
    try:
        path.unlink()
        return True
    except FileNotFoundError:
        return True
    except OSError as exc:
        logging.getLogger(__name__).warning(
            "mailsink: %s nicht löschbar: %s", path, exc
        )
        return False


def purge_older_than(cutoff: datetime) -> tuple[int, int]:
    """Retention: every sunk mail (and crash-leftover temp file) older
    than the cutoff. Returns (deleted, failures)."""
    deleted = failures = 0
    for directory in candidate_dirs():
        if not directory.is_dir():
            continue
        for path in directory.iterdir():
            if not path.is_file():
                continue
            if _NAME_RE.match(path.name):
                when = file_time(path)
            elif path.name.startswith(".") and path.name.endswith(".tmp"):
                when = datetime.fromtimestamp(path.stat().st_mtime,
                                              timezone.utc)
            else:
                continue
            if when >= cutoff:
                continue
            if _unlink(path):
                deleted += 1
            else:
                failures += 1
    return deleted, failures


def purge_inquiry(inquiry_id, message_ids=()) -> tuple[int, int]:
    """Art. 17: every sunk mail of one inquiry — tagged with it, or
    carrying one of its recorded outbound Message-IDs."""
    wanted_id = str(inquiry_id)
    wanted_msgids = {m.strip() for m in message_ids if m}
    deleted = failures = 0
    for directory in candidate_dirs():
        for path in _files(directory):
            try:
                headers = _headers(path)
            except OSError:
                continue
            tagged = str(headers.get(INQUIRY_HEADER) or "") == wanted_id
            msgid = str(headers.get("Message-ID") or "").strip()
            if not (tagged or (msgid and msgid in wanted_msgids)):
                continue
            if _unlink(path):
                deleted += 1
            else:
                failures += 1
    return deleted, failures
