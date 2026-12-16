"""Source-independent ingest for tender notices (T1).

Parsers (ted.py, doee.py, kerndaten.py) normalize their source's payload
into one plain-dict contract and hand it here. This module owns: scoring
(relevance.py, with the configured threshold), raw-payload archival
(files written pre-commit, like intake — an orphaned file on rollback is
harmless, a committed row without its file would not be), idempotent
insertion (publications are immutable; a re-poll of the same notice id
is a no-op), and the cross-source duplicate FLAG (a German notice arrives
via TED and the national feed; both rows stay, the later one points at
the earlier — intake-dedupe philosophy, flag never suppress).

Record contract (parser -> ingest):
    source, source_notice_id           required str
    procedure_id, notice_type, title, buyer_name, buyer_country,
    buyer_main_activity, contract_nature ("supplies"|"works"|"services"),
    currency, legal_basis, source_url  optional str
    cpv_codes                          list[str]
    publication_date, deadline         tz-aware datetime | None
    framework                          bool | None
    estimated_value                    Decimal | None
    raw_payload                        str (archived verbatim)
    raw_suffix                         file suffix, e.g. "json", "xml"

Kerndaten amendments arrive as source_notice_id 'base@lastmod' (a new
publication of an amended record). Because some KDQs re-stamp lastmod
batch-wide without content changes, an amendment whose payload is
IDENTICAL to an already-stored sibling is a no-op, not a new row.
"""

import uuid
from datetime import timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.models import TenderNotice
from app.tenders.relevance import score_notice

# how far apart two publications may lie and still count as the same
# tender seen through two sources (TED vs national feed publish within
# days of each other; without a bound, folded title+buyer matches
# produced false twins ACROSS YEARS in review)
TWIN_WINDOW = timedelta(days=14)


def _archive(record: dict) -> str | None:
    payload = record.get("raw_payload")
    if not payload:
        return None
    from app import rawstore
    base = rawstore.root() / "tenders" / record["source"]
    base.mkdir(parents=True, exist_ok=True)
    suffix = record.get("raw_suffix", "json")
    path = base / f"{uuid.uuid4().hex}.{suffix}"
    # newline="": the archive must be BYTE-verbatim. Default text mode
    # translates on write, so a payload that already carried CRLF (most
    # HTTP sources do) landed on disk with doubled carriage returns —
    # a corrupted archive that no longer equalled the payload it came
    # from, which turned every re-poll into a phantom amendment.
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write(payload)
    return rawstore.relativize(path)


def _same_payload(left: str, right: str) -> bool:
    """Same publication content, regardless of line endings.

    Archives written before the verbatim-write fix carry translated
    endings, so a raw comparison reported every re-polled CRLF
    payload as a fresh amendment.
    """
    cr, lf = chr(13), chr(10)

    def norm(text):
        return (text or "").replace(cr + lf, lf).replace(cr, lf)

    return norm(left) == norm(right)


def _fold(text: str | None) -> str:
    return " ".join((text or "").lower().split())


def _cross_source_twin(session, record: dict) -> TenderNotice | None:
    """The same publication seen through another source. Exact procedure-id
    match is authoritative (eForms BT-04 travels with the notice); the
    title+buyer fallback catches sources that lack it — bounded to a
    publication-date window (false cross-year twins otherwise, and the
    bound turns a full-table Python scan into an indexed range query).
    Deterministic: oldest matching row wins. Same-source rows are never
    twins — those are distinct publications by definition."""
    procedure_id = record.get("procedure_id")
    if procedure_id:
        twin = session.execute(select(TenderNotice).where(
            TenderNotice.procedure_id == procedure_id,
            TenderNotice.source != record["source"],
            TenderNotice.notice_type == record.get("notice_type"),
        ).order_by(TenderNotice.created_at)).scalars().first()
        if twin:
            return twin
    title, buyer = _fold(record.get("title")), _fold(record.get("buyer_name"))
    published = record.get("publication_date")
    if not title or not buyer or published is None:
        return None
    # column-only scan: hydrating every ORM row in the ±14d window for
    # every ingested notice was measurable overhead on backfills
    candidates = session.execute(select(
        TenderNotice.id, TenderNotice.title, TenderNotice.buyer_name,
    ).where(
        TenderNotice.source != record["source"],
        TenderNotice.notice_type == record.get("notice_type"),
        TenderNotice.publication_date >= published - TWIN_WINDOW,
        TenderNotice.publication_date <= published + TWIN_WINDOW,
    ).order_by(TenderNotice.created_at))
    for cand_id, cand_title, cand_buyer in candidates:
        if _fold(cand_title) == title and _fold(cand_buyer) == buyer:
            return session.get(TenderNotice, cand_id)
    return None


def ingest(session, record: dict) -> tuple[TenderNotice, bool]:
    """Insert one notice; returns (row, created). Idempotent on
    (source, source_notice_id) — publications are immutable, so an
    existing row short-circuits without touching anything."""
    existing = session.execute(select(TenderNotice).where(
        TenderNotice.source == record["source"],
        TenderNotice.source_notice_id == record["source_notice_id"],
    )).scalars().first()
    if existing is not None:
        return existing, False

    # amendment with UNCHANGED content = a KDQ's batch-wide lastmod
    # re-stamp, not a new publication — comparing against the archived
    # sibling payloads keeps phantom re-stamps from piling up as
    # duplicate rows (the network fetch already happened; storage and
    # relevance rows must not follow)
    base_id, at, _ = record["source_notice_id"].partition("@")
    if at:
        payload = record.get("raw_payload") or ""
        siblings = session.execute(select(
            TenderNotice.id, TenderNotice.raw_ref,
        ).where(
            TenderNotice.source == record["source"],
            (TenderNotice.source_notice_id == base_id)
            | TenderNotice.source_notice_id.startswith(
                base_id + "@", autoescape=True),
        ).order_by(TenderNotice.created_at.desc()))
        from app import rawstore
        for sib_id, sib_ref in siblings:
            sib_path = rawstore.resolve(sib_ref)
            if sib_path is None or not sib_path.exists():
                continue
            # line-ending-insensitive: identity here means "the same
            # publication", and archives written before the verbatim fix
            # carry translated endings. Comparing raw made every re-poll
            # of a CRLF payload look like a new amendment, and that is
            # what the AMENDMENT_CAP then spent itself on.
            if _same_payload(sib_path.read_text(encoding="utf-8"), payload):
                return session.get(TenderNotice, sib_id), False

    relevance = score_notice(
        record.get("title"), record.get("cpv_codes") or [],
        record.get("contract_nature"), record.get("buyer_main_activity"),
        cpv_families=tuple(settings.tender_cpv_family_list),
        threshold=settings.tender_relevance_threshold,
    )
    twin = _cross_source_twin(session, record)
    notice = TenderNotice(
        source=record["source"],
        source_notice_id=record["source_notice_id"],
        procedure_id=record.get("procedure_id"),
        notice_type=record.get("notice_type"),
        title=record.get("title"),
        buyer_name=record.get("buyer_name"),
        buyer_country=record.get("buyer_country"),
        buyer_main_activity=record.get("buyer_main_activity"),
        cpv_codes=record.get("cpv_codes") or [],
        contract_nature=record.get("contract_nature"),
        publication_date=record.get("publication_date"),
        deadline=record.get("deadline"),
        deadline_kind=record.get("deadline_kind"),
        framework=record.get("framework"),
        estimated_value=record.get("estimated_value"),
        currency=record.get("currency"),
        legal_basis=record.get("legal_basis"),
        source_url=record.get("source_url"),
        relevance_score=relevance.score,
        relevance_reasons=relevance.reasons,
        relevant=relevance.relevant,
        cross_source_duplicate_of=twin.id if twin else None,
        raw_ref=_archive(record),
    )
    # Check-then-insert leaves a race window when two pollers ingest the
    # same notice concurrently: the unique constraint wins, the batch
    # must not die. Savepoint + re-select turns the loser into a no-op.
    # The flush MUST happen inside the savepoint — outside it, the
    # violation would surface later and poison the whole session.
    try:
        with session.begin_nested():
            session.add(notice)
            session.flush()
    except IntegrityError:
        existing = session.execute(select(TenderNotice).where(
            TenderNotice.source == record["source"],
            TenderNotice.source_notice_id == record["source_notice_id"],
        )).scalars().first()
        return existing, False
    return notice, True
