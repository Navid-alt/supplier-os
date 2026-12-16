"""Tender document acquisition (T3): links always, direct files where a
public URL serves them, portals via the human — automated logins never.

Probe-verified source behavior (2026-08-03):
  kerndaten  URL_DOCUMENT on ~99% of competition records — but DIRTY
             free-text (prose sentences, scheme-less hosts, e-mail
             addresses in the wild) → scheme-validated before storing;
             DOCUMENT_FULL / DOCUMENT_RESTRICTED presence flags noted
  ted        the notice's own links.xml.MUL serves the full eForms XML;
             document URLs = BT-15, repeated per lot:
             CallForTendersDocumentReference > Attachment >
             ExternalReference > URI (deduped); restriction = sibling
             DocumentType 'restricted-document'
  doee       same BT-15 path inside the day's eforms.zip (files named
             {noticeIdentifier}-{noticeVersion}.xml)

Downloads: BT-15 is a portal landing page ~100% of the time. What IS
publicly fetchable: (a) URLs that are themselves LV-ish files, (b) the
Cosinex/DTVP family — the largest German platform — whose public
'/documents' page links a Vergabeunterlagen_<id>.zip that answers
anonymously (verified live). ZIPs are unpacked and LV-format members
become their own file documents. Everything else stays a stored link for
the reviewer + scripts.ingest_lv.
"""

import hashlib
import io
import json
import logging
import re
import time
import uuid
import xml.etree.ElementTree as ET
import zipfile
from contextlib import suppress
from datetime import datetime, timezone
from html import unescape as html_unescape
from pathlib import Path

import httpx
from sqlalchemy import or_, select

from app import rawstore
from app.models import TenderDocument, TenderNotice
from app.tenders import safexml
from app.tenders.lv import detect_format
from app.tenders.safexml import local_name as _local

logger = logging.getLogger(__name__)

# NO .x84/.d84: phase 84 is a submitted BID (bidder prices riding the
# LV skeleton), not the tender's Leistungsverzeichnis — auto-ingesting
# one would put a competitor's document into the position store
LV_SUFFIXES = (".x81", ".x82", ".x83", ".d81", ".d82", ".d83",
               ".p83", ".onlv")
_URL_RE = re.compile(r"^https?://", re.I)
_DTVP_ZIP_RE = re.compile(
    r'href="([^"]*Vergabeunterlagen[^"]*\.zip[^"]*)"', re.I)


def eforms_archive_ref(notice) -> str | None:
    """Raw-store ref holding the notice's eForms XML, if any.

    `at_eforms` archives the eForms XML directly as `raw_ref`, whereas
    `ted`/`doee` keep search JSON in `raw_ref` and archive eForms XML in
    `eforms_ref`.
    """
    return notice.eforms_ref or (
        notice.raw_ref if notice.source == "at_eforms" else None
    )


def _store_dir() -> Path:
    path = rawstore.root() / "tenders" / "documents"
    path.mkdir(parents=True, exist_ok=True)
    return path


def _archive_eforms(notice, payload: bytes, session=None) -> None:
    """T4: the full eForms XML is the structured criteria layer — it is
    fetched HERE anyway (BT-15 link extraction), archiving it costs
    nothing extra and criteria parsing replays from the archive.
    Idempotent: first archive wins (publications are immutable)."""
    if notice.eforms_ref:
        return
    base = rawstore.root() / "tenders" / "eforms"
    base.mkdir(parents=True, exist_ok=True)
    path = base / f"{uuid.uuid4().hex}.xml"
    path.write_bytes(payload)
    notice.eforms_ref = rawstore.relativize(path)
    if session is not None:
        rawstore.discard_unless_committed(session, notice.eforms_ref)


def _add_link(session, notice, url: str, note: str | None) -> bool:
    url = (url or "").strip()
    if not _URL_RE.match(url):
        return False        # dirty free-text: prose, e-mail, bare host
    if len(url) > 1024:
        # the column is String(1024); one oversized URL would kill the
        # whole batch commit at flush — every link of the run lost
        logger.warning("documents: URL exceeds 1024 chars, skipped (%s…)", url[:60])
        return False
    exists = session.execute(select(TenderDocument).where(
        TenderDocument.notice_id == notice.id,
        TenderDocument.url == url)).scalars().first()
    if exists:
        return False
    session.add(TenderDocument(notice_id=notice.id, kind="link",
                               url=url, note=note))
    return True


# -------------------------------------------------------- link collection

def _links_from_kerndaten(notice, payload: str) -> list[tuple[str, str]]:
    try:
        root = safexml.fromstring(payload.encode("utf-8"))
    except ET.ParseError:
        return []
    flags = {_local(n.tag) for n in root.iter()}
    note = ("Unterlagen vollständig" if "DOCUMENT_FULL" in flags
            else "Unterlagen eingeschränkt" if "DOCUMENT_RESTRICTED"
            in flags else None)
    links = []
    for node in root.iter():
        if _local(node.tag) in ("URL_DOCUMENT", "URL_PARTICIPATION") \
                and node.text:
            label = ("Vergabeunterlagen" if _local(node.tag)
                     == "URL_DOCUMENT" else "Teilnahme")
            links.append((node.text.strip(),
                          f"{label}" + (f" · {note}" if note else "")))
    return links


def _links_from_eforms(xml_payload: bytes) -> list[tuple[str, str]]:
    """BT-15 (deduped across lots) + BT-124 access tools; restriction
    per BT-14 noted, never hidden."""
    try:
        root = safexml.fromstring(xml_payload)
    except ET.ParseError:
        return []
    links: list[tuple[str, str]] = []
    seen: set = set()
    for ref in root.iter():
        if _local(ref.tag) != "CallForTendersDocumentReference":
            continue
        restricted = any(
            _local(c.tag) == "DocumentType"
            and (c.text or "").strip() == "restricted-document"
            for c in ref.iter())
        for uri in ref.iter():
            if _local(uri.tag) == "URI" and uri.text \
                    and uri.text.strip() not in seen:
                seen.add(uri.text.strip())
                links.append((uri.text.strip(),
                              "Vergabeunterlagen (eingeschränkt)"
                              if restricted else "Vergabeunterlagen"))
    for node in root.iter():
        if _local(node.tag) == "AccessToolsURI" and node.text \
                and node.text.strip() not in seen:
            seen.add(node.text.strip())
            links.append((node.text.strip(), "Zugangswerkzeug"))
    return links


def _store_links(session, notice, links, stats: dict) -> int:
    """Add the notice's links; dirty ones are counted, never stored."""
    added = 0
    for url, note in links:
        if _add_link(session, notice, url, note):
            added += 1
            stats["links"] += 1
        else:
            stats["skipped_dirty"] += 1
    return added


_DOEE_EXPORT_URL = "https://oeffentlichevergabe.de/api/notice-exports"


def _mark_no_links(session, notice, added: int) -> None:
    """Zero-link notices get a marker row — otherwise they are re-scanned
    forever and starve newer notices out of the limited selection window."""
    if added == 0:
        session.add(TenderDocument(
            notice_id=notice.id, kind="none",
            note="keine verwertbaren Links gefunden"))


def _match_doee_member(names: list[str], source_notice_id: str) -> str | None:
    """Match a DÖE export member name: exact `{uuid}-{version}.xml` first,
    then UUID prefix fallback."""
    exact = f"{source_notice_id}.xml"
    member = next((m for m in names if m.endswith(exact)), None)
    if member is None:
        notice_uuid = source_notice_id.rsplit("-", 1)[0]
        member = next((m for m in names if m.startswith(notice_uuid)), None)
    return member


def _fetch_doee_eforms_members(
    client: httpx.Client,
    day: str,
    day_notices: list[TenderNotice],
    *,
    log_prefix: str,
) -> tuple[dict[uuid.UUID, bytes], set[uuid.UUID], set[uuid.UUID]] | None:
    """Download one DÖE day-zip (bounded) and extract XML members for
    `day_notices`. Returns `(found, missing, unreadable)` or `None` if
    the day-zip fetch/open itself failed."""
    time.sleep(1)
    try:
        zip_bytes, _ = _bounded_get(
            client,
            _DOEE_EXPORT_URL,
            MAX_ZIP_BYTES,
            params={"pubDay": day, "format": "eforms.zip"},
        )
        archive_ctx = zipfile.ZipFile(io.BytesIO(zip_bytes))
    except Exception as exc:
        logger.warning("%s: doee eforms %s -> %s", log_prefix, day, exc)
        return None

    found: dict[uuid.UUID, bytes] = {}
    missing: set[uuid.UUID] = set()
    unreadable: set[uuid.UUID] = set()
    with archive_ctx as archive:
        names = archive.namelist()
        for notice in day_notices:
            member = _match_doee_member(names, notice.source_notice_id)
            if member is None:
                missing.add(notice.id)
                continue
            try:
                with archive.open(member) as fh:
                    payload = fh.read(MAX_XML_BYTES + 1)
                if len(payload) > MAX_XML_BYTES:
                    raise ValueError(
                        f"eForms member exceeds {MAX_XML_BYTES} bytes cap"
                    )
            except Exception as exc:
                logger.warning(
                    "%s: doee member %s unreadable: %s", log_prefix, member, exc
                )
                unreadable.add(notice.id)
                continue
            found[notice.id] = payload
    return found, missing, unreadable


def _collect_notice_links(
    session,
    notice: TenderNotice,
    client: httpx.Client,
    stats: dict,
    doee_days: dict[str, list[TenderNotice]],
) -> None:
    """Process one notice in `collect_links` (or defer DÖE notices to the
    day-zip pass). Contained per notice so one failure never aborts the run."""
    try:
        eforms_path = (
            rawstore.resolve(notice.eforms_ref)
            if notice.source == "ted" else None
        )
        if eforms_path is not None and eforms_path.exists():
            added = _store_links(
                session, notice,
                _links_from_eforms(eforms_path.read_bytes()), stats,
            )
            _mark_no_links(session, notice, added)
            return

        raw_path = rawstore.resolve(notice.raw_ref)
        if raw_path is None or not raw_path.exists():
            # ENVIRONMENTAL, not terminal: an unreadable archive must not
            # stamp a permanent 'none' marker.
            logger.warning(
                "documents: %s:%s -> raw archive unreadable (%s), retried later",
                notice.source, notice.source_notice_id, notice.raw_ref,
            )
            return

        raw = raw_path.read_text(encoding="utf-8", errors="replace")
        links: list[tuple[str, str]] = []
        if notice.source == "kerndaten":
            links = _links_from_kerndaten(notice, raw)
        elif notice.source == "at_eforms":
            links = _links_from_eforms(raw.encode("utf-8"))
        elif notice.source == "ted":
            xml_url = None
            with suppress(json.JSONDecodeError):
                xml_url = (json.loads(raw).get("links") or {}) \
                    .get("xml", {}).get("MUL")
            if xml_url:
                time.sleep(1)
                try:
                    xml_bytes, _ = _bounded_get(client, xml_url, MAX_XML_BYTES)
                except httpx.HTTPStatusError as exc:
                    # TRANSIENT: an HTTP error on the XML fetch says nothing
                    # about the notice's links — never stamp 'none' here.
                    logger.warning(
                        "documents: ted xml %s -> HTTP %s, retried next run",
                        xml_url, exc.response.status_code,
                    )
                    return
                _archive_eforms(notice, xml_bytes, session=session)
                links = _links_from_eforms(xml_bytes)
        elif notice.source == "doee":
            try:
                day = json.loads(raw).get("pub_day")
            except json.JSONDecodeError:
                day = None
            if day:
                doee_days.setdefault(day, []).append(notice)
                return  # finished after the day-zip pass
        added = _store_links(session, notice, links, stats)
    except Exception as exc:
        logger.warning(
            "documents: %s:%s -> %s",
            notice.source, notice.source_notice_id, exc,
        )
        return  # contained; no marker, retried later
    _mark_no_links(session, notice, added)


def collect_links(session, client: httpx.Client | None = None,
                  limit: int = 50) -> dict:
    """Store document links for relevant COMPETITION notices that have
    none yet. TED needs one polite XML fetch per notice; DÖE one day-zip
    per publication day; kerndaten reads the local archive only."""
    own_client = client is None
    client = client or httpx.Client(timeout=60, follow_redirects=True)
    stats = {"notices": 0, "links": 0, "skipped_dirty": 0}
    try:
        with_docs = select(TenderDocument.notice_id).distinct()
        notices = session.execute(select(TenderNotice).where(
            TenderNotice.relevant.is_(True),
            TenderNotice.notice_type == "competition",
            TenderNotice.id.not_in(with_docs),
        ).order_by(TenderNotice.created_at, TenderNotice.id).limit(limit)
        ).scalars().all()

        doee_days: dict[str, list[TenderNotice]] = {}
        for notice in notices:
            stats["notices"] += 1
            _collect_notice_links(session, notice, client, stats, doee_days)

        for day, day_notices in doee_days.items():
            fetched = _fetch_doee_eforms_members(
                client, day, day_notices, log_prefix="documents"
            )
            if fetched is None:
                continue
            found, missing, _unreadable = fetched
            for notice in day_notices:
                if notice.id in missing:
                    logger.warning(
                        "documents: doee %s not in %s export",
                        notice.source_notice_id, day,
                    )
                    _mark_no_links(session, notice, 0)
                    continue
                payload = found.get(notice.id)
                if payload is None:
                    continue  # unreadable member: no marker, retried later
                _archive_eforms(notice, payload, session=session)
                added = _store_links(
                    session, notice, _links_from_eforms(payload), stats
                )
                _mark_no_links(session, notice, added)
        session.commit()
    finally:
        if own_client:
            client.close()
    return stats


def collect_eforms(session, client: httpx.Client | None = None,
                   limit: int = 50) -> dict:
    """Backfill pass (T4a): archive the eForms XML for relevant
    competitions that predate the archive wiring — collect_links only
    touches notices without document rows, so already-collected notices
    need this dedicated sweep. TED: one polite fetch per notice; DÖE:
    one day-zip per publication day. Kerndaten has no eForms layer
    (pre-sunset legacy)."""
    own_client = client is None
    client = client or httpx.Client(timeout=60, follow_redirects=True)
    stats = {"archived": 0, "failed": 0}
    try:
        notices = session.execute(select(TenderNotice).where(
            TenderNotice.relevant.is_(True),
            TenderNotice.notice_type == "competition",
            TenderNotice.source.in_(("ted", "doee")),
            TenderNotice.eforms_ref.is_(None),
        ).order_by(TenderNotice.created_at, TenderNotice.id).limit(limit)
        ).scalars().all()
        doee_days: dict[str, list[TenderNotice]] = {}
        for notice in notices:
            raw_path = rawstore.resolve(notice.raw_ref)
            raw = raw_path.read_text(
                encoding="utf-8", errors="replace") \
                if raw_path is not None and raw_path.exists() else ""
            try:
                payload = json.loads(raw) if raw else {}
            except json.JSONDecodeError:
                payload = {}
            if notice.source == "ted":
                xml_url = (payload.get("links") or {}).get(
                    "xml", {}).get("MUL")
                if not xml_url:
                    continue
                time.sleep(1)
                try:
                    xml_bytes, _ = _bounded_get(client, xml_url, MAX_XML_BYTES)
                except Exception as exc:
                    stats["failed"] += 1
                    logger.warning("eforms: %s -> %s", xml_url, exc)
                    continue
                _archive_eforms(notice, xml_bytes, session=session)
                stats["archived"] += 1
            else:
                day = payload.get("pub_day")
                if day:
                    doee_days.setdefault(day, []).append(notice)
        for day, day_notices in doee_days.items():
            fetched = _fetch_doee_eforms_members(
                client, day, day_notices, log_prefix="eforms"
            )
            if fetched is None:
                stats["failed"] += len(day_notices)
                continue
            found, missing, unreadable = fetched
            stats["failed"] += len(missing) + len(unreadable)
            for notice in day_notices:
                xml_bytes = found.get(notice.id)
                if xml_bytes is None:
                    continue
                _archive_eforms(notice, xml_bytes, session=session)
                stats["archived"] += 1
        session.commit()
    finally:
        if own_client:
            client.close()
    return stats


# ------------------------------------------------------------ downloads

# caps against tarpits, decompression bombs, and disk-fill from URLs
# that ultimately come out of notice payloads
MAX_XML_BYTES = 20 * 1024 * 1024         # one TED/DÖE eForms XML
MAX_FILE_BYTES = 50 * 1024 * 1024        # one direct LV download
MAX_PAGE_BYTES = 5 * 1024 * 1024         # the DTVP documents page
MAX_ZIP_BYTES = 250 * 1024 * 1024        # a Vergabeunterlagen ZIP
MAX_MEMBER_BYTES = 50 * 1024 * 1024      # one UNCOMPRESSED zip member

_INVALID_FILENAME = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
_SHA256_CHUNK_BYTES = 64 * 1024


def _bounded_get(client: httpx.Client, url: str,
                 cap: int, *,
                 params: dict | None = None) -> tuple[bytes, str | None]:
    """GET with a hard byte cap — Content-Length lies and tarpits
    exist; the cap applies to what actually arrives."""
    stream_kwargs = {"params": params} if params is not None else {}
    with client.stream("GET", url, **stream_kwargs) as response:
        response.raise_for_status()
        content_type = response.headers.get("content-type")
        chunks: list[bytes] = []
        total = 0
        for chunk in response.iter_bytes():
            total += len(chunk)
            if total > cap:
                raise ValueError(f"download exceeds {cap} bytes cap")
            chunks.append(chunk)
    return b"".join(chunks), content_type


def _file_sha256(path: Path) -> bytes:
    """Stream a file in 64 KB chunks to compute SHA-256 without loading
    large ZIPs fully into RAM."""
    hasher = hashlib.sha256()
    with path.open("rb") as fh:
        while chunk := fh.read(_SHA256_CHUNK_BYTES):
            hasher.update(chunk)
    return hasher.digest()


def same_content_document(session, notice_id,
                          payload: bytes) -> TenderDocument | None:
    """The notice's existing kind='file' document with byte-identical
    content, else None."""
    digest = hashlib.sha256(payload).digest()
    size = len(payload)
    rows = session.execute(select(TenderDocument).where(
        TenderDocument.notice_id == notice_id,
        TenderDocument.kind == "file",
        TenderDocument.local_path.is_not(None),
    ).order_by(TenderDocument.created_at, TenderDocument.id)).scalars()
    for row in rows:
        path = rawstore.resolve(row.local_path)
        try:
            if path is None or path.stat().st_size != size:
                continue
            if _file_sha256(path) == digest:
                return row
        except OSError:
            continue
    return None


def _save_file(session, notice_id, url: str, filename: str,
               payload: bytes, content_type: str | None,
               note: str) -> TenderDocument:
    twin = same_content_document(session, notice_id, payload)
    if twin is not None:
        # identical bytes are ONE document: a second row would parse the
        # same LV into a second set of positions
        logger.info(
            "documents: %s from %s is byte-identical to document %s (%s) — "
            "not stored twice",
            filename, url, twin.id, twin.filename,
        )
        return twin
    safe_name = _INVALID_FILENAME.sub("_", filename)[:80]
    local = _store_dir() / f"{uuid.uuid4().hex}-{safe_name}"
    local.write_bytes(payload)
    rel_path = rawstore.relativize(local)
    rawstore.discard_unless_committed(session, rel_path)
    document = TenderDocument(
        notice_id=notice_id, kind="file", url=url,
        filename=filename[:255],
        content_type=(content_type or "")[:128] or None,
        local_path=rel_path,
        fmt=detect_format(payload, filename),
        fetched_at=datetime.now(timezone.utc), note=note)
    session.add(document)
    session.flush()
    return document


# PDF members worth keeping from a Vergabeunterlagen ZIP: the documents
# that CARRY participation criteria (T5a feed for tender_extract).
# Filename-gated — plans, GAEB attachments and price sheets stay out;
# a criteria doc named outside this vocabulary is found via ingest_lv's
# manual path, never guessed at
_CRITERIA_DOC_RE = re.compile(
    r"teilnahme|bewerbung|eignung|aufforderung|bedingung|bewerber|"
    r"vergabeunterlag|angebotsschreiben|formblatt|erklaerung|erklärung",
    re.I)
MAX_PDF_MEMBERS = 10        # per ZIP — a runaway form collection stays out
# Per-member size was bounded but NOTHING bounded the archive as a
# whole: LV members were unlimited in number, so a crafted (or merely
# absurd) ZIP could write member_cap x members to disk from one 250 MB
# download — the classic decompression bomb. Both budgets are loud when
# they bite; the numbers are far above any real Vergabeunterlagen ZIP.
MAX_ZIP_MEMBERS = 2000      # entries EXAMINED per archive
MAX_LV_MEMBERS = 50         # LV files extracted per archive
MAX_TOTAL_EXTRACTED = 300 * 1024 * 1024     # bytes written per archive


def _unpack_zip(session, notice_id, url: str, payload: bytes) -> int:
    saved = pdf_saved = 0
    extracted = 0
    try:
        archive_ctx = zipfile.ZipFile(io.BytesIO(payload))
    except zipfile.BadZipFile:
        return 0
    with archive_ctx as archive:
        names = archive.namelist()
        if len(names) > MAX_ZIP_MEMBERS:
            logger.warning(
                "documents: zip %s holds %d entries, examining the first %d",
                url, len(names), MAX_ZIP_MEMBERS,
            )
            names = names[:MAX_ZIP_MEMBERS]
        for member in names:
            lower = member.lower()
            is_lv = any(lower.endswith(s) for s in LV_SUFFIXES)
            is_criteria_pdf = (lower.endswith(".pdf")
                               and _CRITERIA_DOC_RE.search(Path(member).name)
                               and pdf_saved < MAX_PDF_MEMBERS)
            if is_lv and saved >= MAX_LV_MEMBERS:
                logger.warning(
                    "documents: zip %s: LV member cap (%d) reached, rest skipped",
                    url, MAX_LV_MEMBERS,
                )
                is_lv = False
            if not (is_lv or is_criteria_pdf):
                continue
            if extracted >= MAX_TOTAL_EXTRACTED:
                logger.warning(
                    "documents: zip %s: extraction budget (%d bytes) exhausted, "
                    "rest skipped",
                    url, MAX_TOTAL_EXTRACTED,
                )
                break
            # bounded read: the header's file_size is a claim, not a fact —
            # read cap+1 and reject on overflow instead of trusting it
            with archive.open(member) as fh:
                data = fh.read(MAX_MEMBER_BYTES + 1)
            if len(data) > MAX_MEMBER_BYTES:
                logger.warning(
                    "documents: zip member %s exceeds %d bytes uncompressed, "
                    "skipped",
                    member, MAX_MEMBER_BYTES,
                )
                continue
            extracted += len(data)
            document = _save_file(
                session, notice_id, url, Path(member).name, data, None,
                "aus Vergabeunterlagen-ZIP entpackt"
                + (" (Kriteriendokument)" if is_criteria_pdf else ""))
            if is_criteria_pdf:
                document.fmt = "pdf"    # detect_format knows LV formats only
                pdf_saved += 1
            else:
                saved += 1
    return saved


def _is_dtvp_host(url: str) -> bool:
    """HOST check, not substring — 'evil.example/dtvp.de/documents'
    must never make this client fetch and unpack a ZIP from an
    arbitrary server (the URLs originate in notice payloads)."""
    try:
        host = (httpx.URL(url).host or "").lower()
    except Exception:
        return False
    return host == "dtvp.de" or host.endswith(".dtvp.de")


def _mark_link_terminal(link: TenderDocument, note: str | None) -> None:
    link.fetched_at = datetime.now(timezone.utc)
    if note:
        link.note = f"{link.note} · {note}" if link.note else note


def _download_lv_link(
    session, client: httpx.Client, link: TenderDocument, url: str,
    lower: str, stats: dict,
) -> None:
    payload, content_type = _bounded_get(client, url, MAX_FILE_BYTES)
    if detect_format(payload, Path(lower).name) is None:
        # a 200 with HTML (portal login) or other junk on an LV-suffixed URL:
        # saving it as kind='file' would silently satisfy the notice with garbage
        stats["junk"] += 1
        _mark_link_terminal(
            link, "liefert kein LV-Format (Portal-Login nötig?)"
        )
        session.commit()
        return
    filename = Path(lower).name or "unterlagen"
    _save_file(
        session, link.notice_id, url, filename,
        payload, content_type, "direkter Download",
    )
    _mark_link_terminal(link, None)
    stats["files"] += 1
    session.commit()


def _download_dtvp_zip(
    session, client: httpx.Client, link: TenderDocument, url: str, stats: dict,
) -> None:
    page, _ = _bounded_get(client, url, MAX_PAGE_BYTES)
    match = _DTVP_ZIP_RE.search(page.decode("utf-8", errors="replace"))
    if not match:
        _mark_link_terminal(
            link,
            "keine öffentliche Vergabeunterlagen-ZIP auf der Dokumentseite",
        )
        session.commit()
        return
    href = html_unescape(match.group(1))
    zip_url = httpx.URL(url).join(href)
    if (not _is_dtvp_host(str(zip_url))
            or zip_url.scheme not in ("http", "https")):
        # hop 2 comes out of fetched page content — never leave dtvp.de
        _mark_link_terminal(link, "ZIP-Link verlässt dtvp.de — nicht abrufbar")
        session.commit()
        return
    already = session.execute(select(TenderDocument.id).where(
        TenderDocument.notice_id == link.notice_id,
        TenderDocument.kind == "file",
        TenderDocument.url == str(zip_url),
    ).limit(1)).scalar()
    if already:
        _mark_link_terminal(
            link, "Vergabeunterlagen-ZIP bereits über anderen Link geladen"
        )
        session.commit()
        return
    time.sleep(1)
    payload, content_type = _bounded_get(client, str(zip_url), MAX_ZIP_BYTES)
    document = _save_file(
        session, link.notice_id, str(zip_url),
        "Vergabeunterlagen.zip", payload, content_type,
        "DTVP-Unterlagen (anonym öffentlich)",
    )
    members = _unpack_zip(session, link.notice_id, str(zip_url), payload)
    _mark_link_terminal(link, None)
    stats["files"] += 1
    stats["lv_members"] += members
    if members == 0:
        document.note = (document.note or "") + " · kein LV-Format im ZIP"
    session.commit()


def download_direct(session, client: httpx.Client | None = None,
                    limit: int = 25) -> dict:
    """Fetch what public URLs actually serve: LV-suffixed direct links,
    and the DTVP family's anonymous Vergabeunterlagen ZIP one hop behind
    the stored documents page. Everything else stays a link."""
    own_client = client is None
    client = client or httpx.Client(timeout=120, follow_redirects=True)
    stats = {"checked": 0, "files": 0, "lv_members": 0, "junk": 0}
    try:
        candidate_filter = [
            TenderDocument.url.ilike(f"%{suffix}")
            for suffix in LV_SUFFIXES
        ] + [TenderDocument.url.ilike("%dtvp.de%/documents%")]
        links = session.execute(select(TenderDocument).where(
            TenderDocument.kind == "link",
            TenderDocument.fetched_at.is_(None),
            or_(*candidate_filter),
        ).order_by(TenderDocument.created_at, TenderDocument.id).limit(limit)
        ).scalars().all()

        for link in links:
            url = link.url or ""
            lower = url.lower().split("?")[0]
            is_lv = any(lower.endswith(s) for s in LV_SUFFIXES)
            is_dtvp = _is_dtvp_host(url) and "/documents" in lower
            if not (is_lv or is_dtvp):
                if "dtvp.de" in lower:
                    _mark_link_terminal(
                        link, "Host ist nicht dtvp.de — nicht abrufbar"
                    )
                else:
                    _mark_link_terminal(
                        link,
                        "nach URL-Normalisierung kein direkt abrufbarer Kandidat",
                    )
                session.commit()
                continue
            stats["checked"] += 1
            time.sleep(1)
            try:
                if is_lv:
                    _download_lv_link(session, client, link, url, lower, stats)
                else:
                    _download_dtvp_zip(session, client, link, url, stats)
            except ValueError as exc:
                # size cap: permanent — mark terminal so it is not re-streamed
                session.rollback()
                _mark_link_terminal(link, f"übersteigt Größenlimit ({exc})")
                session.commit()
            except httpx.HTTPStatusError as exc:
                session.rollback()
                status = exc.response.status_code
                if 400 <= status < 500 and status not in (408, 425, 429):
                    _mark_link_terminal(
                        link,
                        f"HTTP {status} — Link nicht (mehr) öffentlich abrufbar",
                    )
                    session.commit()
                else:
                    logger.warning(
                        "documents: %s -> HTTP %s, retried next run",
                        url, status,
                    )
            except Exception as exc:
                # transient (network): no marker — retried next run
                session.rollback()
                logger.warning("documents: %s -> %s", url, exc)
    finally:
        if own_client:
            client.close()
    return stats
