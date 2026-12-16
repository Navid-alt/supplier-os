"""Poll orchestrator: fetch from every CONFIGURED source, ingest, report.

Dormant by default: settings.tender_sources empty means poll() is a
no-op — the same deliberate-activation pattern as the IMAP intake and
the LLM wiring.

Failure containment (review-hardened): each source runs in its own
try/except and its own transaction — a TED outage never prevents the
Austrian poll, and one source's crash never rolls back another's
notices. Errors are collected and re-raised at the END, after every
source had its turn, so the job still lands in the failed registry
(visibility) while damage stays contained. Ingest is idempotent, so the
retrying job simply re-covers the window.
"""

import logging
from datetime import date

from sqlalchemy import select

from app.config import settings
from app.db import SessionLocal
from app.models import TenderNotice
from app.tenders import doee, kerndaten, safexml, ted
from app.tenders.awards import ingest_awards
from app.tenders.store import ingest

logger = logging.getLogger(__name__)


def _known_kerndaten() -> dict:
    """base source_notice_id -> latest amendment marker. The marker is
    the row's ingest time, or the lastmod embedded in an already-stored
    amendment id ('base@lastmod'), whichever is later — kerndaten.fetch
    re-fetches an item only when the KDQ reports it modified AFTER
    that.

    at_eforms rows count too: from 2026-10-01 the Kerndatenquellen
    deliver eForms records, which kerndaten.fetch stores under source
    'at_eforms' (so the eForms-aware document/criteria/award steps
    apply). Left out of this map, every such item would read as NEW on
    every run — re-fetched forever and eating each KDQ's cap."""
    session = SessionLocal()
    try:
        rows = session.execute(select(
            TenderNotice.source_notice_id, TenderNotice.created_at,
        ).where(TenderNotice.source.in_(("kerndaten", "at_eforms")))).all()
    finally:
        session.close()
    known: dict = {}
    for source_id, created in rows:
        base, at, suffix = source_id.partition("@")
        marker = created
        if at:
            stamped = kerndaten._parse_dt(suffix)
            if stamped is not None and (marker is None
                                        or stamped > marker):
                marker = stamped
        if base not in known or (known[base] is not None
                                 and marker is not None
                                 and marker > known[base]):
            known[base] = marker
    return known


def _fetch(source: str, since: date | None, kerndaten_cap: int | None,
           failures: list):
    if source == "ted":
        return ted.fetch(since)
    if source == "doee":
        return doee.fetch(since, failures=failures)
    if source == "kerndaten":
        known = _known_kerndaten()
        if kerndaten_cap:
            return kerndaten.fetch(known_ids=known,
                                   per_kdq_cap=kerndaten_cap,
                                   failures=failures)
        return kerndaten.fetch(known_ids=known, failures=failures)
    if source == "at_eforms":
        from app.tenders import at_eforms
        session = SessionLocal()
        try:
            known = set(session.execute(
                select(TenderNotice.source_notice_id).where(
                    TenderNotice.source == "at_eforms")).scalars())
        finally:
            session.close()
        return at_eforms.fetch(known_ids=known, failures=failures)
    raise ValueError(f"unknown tender source '{source}'")


def _flag_result_for_bid(session, notice) -> None:
    """A result notice landing on a procedure in the bid arc — the
    won/lost proposal event the desk surfaces. Resolves the procedure
    via the notice's OWN key and, when that misses, via its cross-
    source twin's key (a DÖE result for a TED-discovered procedure
    carries a different procedure_id — review find). Idempotent per
    (procedure, notice): re-polls must not re-flag."""
    from sqlalchemy import select as _select

    from app.models import TenderEvent, TenderNotice, TenderProcedure
    from app.tenders.procedure import procedure_key_for, record_event

    BID_ARC = ("decided_bid", "package_draft", "package_ready",
               "submitted")
    keys = [procedure_key_for(notice)]
    if notice.cross_source_duplicate_of is not None:
        original = session.get(TenderNotice,
                               notice.cross_source_duplicate_of)
        if original is not None:
            keys.append(procedure_key_for(original))
    procedure = session.execute(_select(TenderProcedure).where(
        TenderProcedure.procedure_key.in_(keys),
    ).order_by(TenderProcedure.created_at)).scalars().first()
    if procedure is None or procedure.status not in BID_ARC:
        return
    already = session.execute(_select(TenderEvent).where(
        TenderEvent.procedure_id == procedure.id,
        TenderEvent.event == "result_arrived",
        TenderEvent.detail["notice"].astext == str(notice.id),
    )).scalars().first()
    if already is not None:
        return
    record_event(session, procedure, "worker:tender_poll",
                 "result_arrived", {
                     "notice": str(notice.id),
                     "source": notice.source,
                     "hint": "Ergebnis veröffentlicht — gewonnen/"
                             "verloren bestätigen und Verfahren "
                             "schließen"})
    logger.info(
        "tender: result arrived for bid procedure %s (%s)",
        procedure.procedure_key, procedure.status,
    )


def poll(sources: list[str] | None = None, since: date | None = None,
         kerndaten_cap: int | None = None) -> dict:
    sources = sources if sources is not None else settings.tender_source_list
    stats: dict = {}
    errors: list[str] = []
    for source in sources:
        fetch_failures: list[str] = []
        try:
            records = _fetch(source, since, kerndaten_cap, fetch_failures)
        except Exception as exc:
            logger.warning("poll: %s fetch failed: %s", source, exc)
            errors.append(f"{source}: {exc}")
            stats[source] = {"error": str(exc)}
            continue

        session = SessionLocal()
        created = relevant = awards = failed = 0
        try:
            for record in records:
                # per-RECORD containment: one record whose insert dies on
                # something other than the idempotency race (an oversized
                # field, a constraint we did not foresee) must not roll
                # back the whole source batch — before this, a single
                # poison record re-failed every poll and livelocked its
                # source permanently (its id never entered known_ids)
                try:
                    with session.begin_nested():
                        notice, was_created = ingest(session, record)
                        created += was_created
                        relevant += was_created and notice.relevant
                        # T2: award rows for relevant results — also on
                        # ALREADY KNOWN notices, so a re-poll with a
                        # richer payload enriches what T1 stored bare
                        # (ingest_awards is idempotent per notice)
                        awards += ingest_awards(session, notice, record)
                        # T6: a RESULT for a procedure we are bidding on
                        # PROPOSES closing the loop — event + flag, the
                        # human confirms won/lost (never auto-closed:
                        # twin/amendment edges make a silent wrong
                        # 'lost' possible). Fires for re-polled notices
                        # too (idempotent inside) — a result ingested
                        # before the bid decision would otherwise never
                        # flag
                        if notice.notice_type == "result":
                            _flag_result_for_bid(session, notice)
                except Exception as exc:
                    failed += 1
                    logger.warning(
                        "poll: %s:%s record failed, SKIPPED: %s",
                        source, record.get("source_notice_id", "?"), exc,
                    )
            session.commit()
            stats[source] = {"fetched": len(records), "created": created,
                             "relevant_new": relevant,
                             "awards_new": awards}
            if failed:
                stats[source]["records_failed"] = failed
                errors.append(f"{source}: {failed} records failed "
                              f"(others committed)")
        except Exception as exc:
            session.rollback()
            logger.warning("poll: %s ingest failed: %s", source, exc)
            errors.append(f"{source}: {exc}")
            stats[source] = {"error": str(exc)}
        finally:
            session.close()
        if fetch_failures:
            stats[source]["fetch_failures"] = fetch_failures
            errors.extend(fetch_failures)
    if errors:
        raise RuntimeError("tender poll finished with source errors — "
                           + " · ".join(errors) + f" — stats: {stats}")
    return stats


def rescore() -> dict:
    """Deterministically re-score EVERY stored notice against the
    current dictionaries and config — an explicit operator action.
    Relevance fields are OUR computed annotation, not published source
    content: the immutability rule protects the latter. Without this,
    every scoring improvement stranded the already-stored 13k+ notices
    on their old verdicts (and reparse_awards' relevance-filter-change
    heal path was a documented promise with no mechanism)."""
    from app.tenders.relevance import score_notice
    session = SessionLocal()
    changed = flipped = 0
    try:
        notices = session.execute(select(TenderNotice)).scalars().all()
        for notice in notices:
            relevance = score_notice(
                notice.title, notice.cpv_codes or [],
                notice.contract_nature, notice.buyer_main_activity,
                cpv_families=tuple(settings.tender_cpv_family_list),
                threshold=settings.tender_relevance_threshold,
            )
            if (relevance.score != notice.relevance_score
                    or relevance.relevant != notice.relevant
                    or relevance.reasons != notice.relevance_reasons):
                flipped += relevance.relevant != notice.relevant
                notice.relevance_score = relevance.score
                notice.relevance_reasons = relevance.reasons
                notice.relevant = relevance.relevant
                changed += 1
        session.commit()
    finally:
        session.close()
    return {"rescored": changed, "relevant_flipped": flipped}


def heal_columns() -> int:
    """Fill NULL legal_basis/source_url from the archived payloads —
    T1's ingest dropped both fields on the floor (parsers emitted them,
    the constructor never copied them). This completes the original
    INSERT from the same archived source data; non-NULL values are
    never touched. kerndaten source_url is unrecoverable from the
    record XML alone (it was the fetch URL) and stays NULL for old
    rows."""
    import json as json_mod

    from app.tenders.kerndaten import _local

    session = SessionLocal()
    healed = 0
    try:
        notices = session.execute(select(TenderNotice).where(
            TenderNotice.legal_basis.is_(None)
            | TenderNotice.source_url.is_(None),
        )).scalars().all()
        for notice in notices:
            from app import rawstore
            raw_path = rawstore.resolve(notice.raw_ref)
            if raw_path is None or not raw_path.exists():
                continue
            try:
                raw = raw_path.read_text(
                    encoding="utf-8", errors="replace")
            except OSError:
                continue
            legal = url = None
            try:
                if notice.source == "ted":
                    html = (json_mod.loads(raw).get("links")
                            or {}).get("html") or {}
                    url = html.get("DEU") or next(iter(html.values()),
                                                  None)
                elif notice.source == "doee":
                    legal = ((json_mod.loads(raw).get("notice") or {})
                             .get("procedureLegalBasis") or "").strip() \
                        or None
                elif notice.source == "kerndaten":
                    root = safexml.fromstring(raw.encode("utf-8"))
                    additional = next(
                        (c for c in root
                         if _local(c.tag) == "ADDITIONAL_CORE_DATA"),
                        None)
                    if additional is not None:
                        names = {_local(c.tag) for c in additional}
                        legal = ("USB" if "BELOWTHRESHOLD" in names
                                 else "OSB" if "ABOVETHRESHOLD" in names
                                 else None)
            except Exception as exc:
                logger.warning(
                    "poll: skipping corrupt raw archive for notice %s: %s",
                    notice.id, exc,
                )
                continue
            wrote = False
            if notice.legal_basis is None and legal:
                notice.legal_basis = legal
                wrote = True
            if notice.source_url is None and url:
                notice.source_url = str(url)[:1024]
                wrote = True
            healed += wrote
        session.commit()
    finally:
        session.close()
    return healed


DEADLINE_SOURCES = ("ted", "at_eforms", "doee", "kerndaten")
NO_ARCHIVE = "no_archive"
UNPARSEABLE = "unparseable"


def _reparsed_deadline(notice) -> tuple | str:
    """(deadline, kind) of a notice ROW from its archived publication
    with today's parsers — or NO_ARCHIVE (the archive is missing on this
    host) / UNPARSEABLE (a stored 'other' marker, e.g. a dead record
    URL); in both cases the row is left alone.

    TED: the search payload archived before 3181bc6 never requested
    BT-1311 (deadline-receipt-request), so a two-stage procedure's only
    deadline is simply absent there — the full eForms XML of the SAME
    publication (collect_eforms, from TED's own links.xml.MUL) carries
    it and wins when it yields anything. at_eforms: the raw archive IS
    the eForms XML. kerndaten: the legacy record (kind stays unknown —
    DATETIME_RECEIPT_TENDERS does not say which door it is)."""
    from app import rawstore
    from app.tenders.at_eforms import eforms_deadline

    def _path(ref):
        path = rawstore.resolve(ref)
        return path if path is not None and path.exists() else None

    def _xml(path):
        try:
            return safexml.fromstring(path.read_bytes())
        except safexml.ET.ParseError:
            return None

    if notice.source == "at_eforms":
        path = _path(notice.raw_ref)
        if path is None:
            return NO_ARCHIVE
        root = _xml(path)
        return UNPARSEABLE if root is None else eforms_deadline(root)
    if notice.source == "ted":
        eforms = _path(notice.eforms_ref)
        root = _xml(eforms) if eforms is not None else None
        if root is not None:
            found = eforms_deadline(root)
            if found[0] is not None:
                return found
        path = _path(notice.raw_ref)
        if path is None:
            return NO_ARCHIVE
        import json as json_mod
        parsed = ted._deadline_and_kind(json_mod.loads(
            path.read_text(encoding="utf-8", errors="replace")))
        return parsed["deadline"], parsed["deadline_kind"]
    if notice.source == "kerndaten":
        path = _path(notice.raw_ref)
        if path is None:
            return NO_ARCHIVE
        record = kerndaten.parse_record(path.read_bytes(),
                                        notice.source_notice_id, "")
        if record is None:
            return UNPARSEABLE
        return record["deadline"], None
    return UNPARSEABLE


def reparse_deadlines(sources: list[str] | None = None,
                      notice_ids: list | None = None) -> dict:
    """Re-derive deadline + deadline_kind of stored notices from their
    ARCHIVED payloads (operator action, the --heal-columns/--rescore
    precedent): these columns are OUR parse of the publication, the
    archived publication itself stays untouched. Rows ingested before
    BT-1311 existed in the parsers carry no participation deadline and
    no kind — 15 of 25 relevant TED competitions had no deadline at all.

    DÖE rows are deliberately NOT written: the CSV row has no deadline
    by design and the notice stays as the source row delivered it; the
    procedure takes its deadline from the eForms XML (assess). Per-
    record savepoint + counted failures; idempotent (a second run finds
    nothing to change). Afterwards every open procedure is re-assessed
    (newest-publication deadline, verdict, expiry) so the corrected
    dates reach the desk in the same run. notice_ids narrows both steps
    to those notices and their procedures (operator precision, tests)."""
    from sqlalchemy import true

    from app.models import TenderCriterion
    from app.tenders.assess import reassess_open

    sources = list(sources or DEADLINE_SOURCES)
    session = SessionLocal()
    counters = ("changed", "unchanged", "failed", NO_ARCHIVE, UNPARSEABLE,
                "by_design")
    stats: dict = {key: 0 for key in counters}
    stats["per_source"] = {}
    try:
        notices = session.execute(select(TenderNotice).where(
            TenderNotice.source.in_(sources),
            TenderNotice.id.in_(notice_ids) if notice_ids is not None
            else true(),
        ).order_by(TenderNotice.created_at, TenderNotice.id)
        ).scalars().all()
        for notice in notices:
            per = stats["per_source"].setdefault(
                notice.source, {key: 0 for key in counters})
            if notice.source == "doee":
                stats["by_design"] += 1
                per["by_design"] += 1
                continue
            try:
                with session.begin_nested():
                    found = _reparsed_deadline(notice)
                    if isinstance(found, str):
                        stats[found] += 1
                        per[found] += 1
                        continue
                    if (notice.deadline, notice.deadline_kind) == found:
                        stats["unchanged"] += 1
                        per["unchanged"] += 1
                        continue
                    notice.deadline, notice.deadline_kind = found
                    session.flush()
                stats["changed"] += 1
                per["changed"] += 1
            except Exception as exc:
                stats["failed"] += 1
                per["failed"] += 1
                logger.warning(
                    "reparse-deadlines: %s:%s failed: %s",
                    notice.source, notice.source_notice_id, exc,
                )
        session.commit()
        procedure_ids = None
        if notice_ids is not None:
            procedure_ids = list(session.execute(
                select(TenderCriterion.procedure_id).where(
                    TenderCriterion.notice_id.in_(notice_ids)).distinct()
            ).scalars())
        stats["procedures"] = reassess_open(session,
                                            procedure_ids=procedure_ids)
        session.commit()
    finally:
        session.close()
    return stats


def reparse_awards() -> int:
    """Extract awards for RELEVANT result notices already in the store,
    from their archived raw payloads — the path for notices ingested
    before T2 existed (run --rescore first after a relevance-filter
    change; this only sees notices that are relevant NOW). Sources
    whose archived payload lacks award data (T1-era ted/doee archives)
    are healed by a normal re-poll instead; kerndaten archives carry the
    full record XML and reparse completely."""
    session = SessionLocal()
    created = 0
    try:
        notices = session.execute(select(TenderNotice).where(
            TenderNotice.notice_type == "result",
            TenderNotice.relevant.is_(True),
        )).scalars().all()
        failures = 0
        from app import rawstore
        for notice in notices:
            raw_path = rawstore.resolve(notice.raw_ref)
            if raw_path is None or not raw_path.exists():
                continue
            try:
                # savepoint per notice: a failure INSIDE a flush would
                # otherwise poison the session and every later notice
                # in the loop would fail too — containment in name only
                with session.begin_nested():
                    record = {
                        "source": notice.source,
                        "notice_type": notice.notice_type,
                        "raw_payload": raw_path.read_text(
                            encoding="utf-8", errors="replace"),
                    }
                    created += ingest_awards(session, notice, record)
            except Exception as exc:
                failures += 1
                logger.warning(
                    "reparse: %s:%s failed: %s",
                    notice.source, notice.source_notice_id, exc,
                )
        if failures:
            logger.warning(
                "reparse: %d notices failed (others committed)", failures
            )
        session.commit()
    finally:
        session.close()
    return created
