"""Criteria harvest orchestration (T4c): notices -> procedures ->
criterion rows.

Three deterministic inputs, one evidence hierarchy (structured >
notice-prose > document):

  structured    archived eForms XML (criteria.py) — the DE-strength tier
  notice-prose  DÖE national notices carry criteria as German free text
                in the purpose description; a deterministic heading scan
                ("Verlangte Nachweise", "Eignungsnachweise", ...) cuts
                the criteria block out and stores it verbatim as ONE
                'sonstig' criterion for the reviewer and the LLM tier —
                deterministic code never invents per-criterion splits
                out of prose
  document      the T3 layer; prose criteria inside Vergabeunterlagen
                are the tender_extract LLM task's input (T4d), never
                parsed heuristically here

Each harvest is an extraction_run (INSERT-only; the latest run is
authoritative). Worker actor: 'worker:tender_assess'.
"""

import json
import logging
import re
import uuid
from datetime import datetime, timezone

from sqlalchemy import select, true

from app.models import TenderCriterion, TenderNotice, TenderProcedure
from app.tenders.criteria import parse_eforms_criteria
from app.tenders.gonogo import assess_procedure
from app.tenders.procedure import P, procedure_for_notice, record_event, transition
from app.tenders.profile import load_profile

logger = logging.getLogger(__name__)

ACTOR = "worker:tender_assess"

# deterministic heading scan for DÖE national prose (measured: 91/315
# criteria-bearing national notices use a "Verlangte Nachweise" heading;
# the rest state criteria without one and reach the LLM tier instead)
_PROSE_HEADINGS = re.compile(
    r"(verlangte\s+nachweise|geforderte\s+nachweise|eignungsnachweise|"
    r"nachweise\s+zur\s+eignung|eignungskriterien)\s*:?", re.I)


def prose_criteria_block(text: str | None) -> str | None:
    """The criteria block of a notice description: from the first
    criteria heading to the end of its paragraph run. Verbatim, single
    block — splitting prose into individual criteria is judgment, and
    judgment is the eval-gated LLM's job."""
    if not text:
        return None
    match = _PROSE_HEADINGS.search(text)
    if not match:
        return None
    block = text[match.start():].strip()
    return block[:8000] or None


def _doee_purpose_text(notice) -> str | None:
    from app import rawstore
    raw_path = rawstore.resolve(notice.raw_ref)
    if raw_path is None or not raw_path.exists():
        return None
    try:
        payload = json.loads(raw_path.read_text(
            encoding="utf-8", errors="replace"))
    except json.JSONDecodeError:
        return None
    purpose = payload.get("purpose") or {}
    return purpose.get("description") or None


def _procedure_deadline(session, procedure, current=None):
    """Across a procedure's notices the NEWEST publication decides ->
    DeadlineState, or None when no notice says anything about deadlines
    (the stored values are then kept — an archive missing on this host
    must not erase a deadline).

    The old rule kept the minimum over all notices — so a corrigendum
    extending every lot's deadline ("Fristerstreckung", real 480470-2025)
    lost to the date it replaced, and a tender still open read "Frist
    abgelaufen" / no-go. An eForms change notice republishes the whole
    notice, so the latest one is authoritative; a Kerndaten amendment row
    ('base@lastmod') is newer than its base at equal publication date.
    Within ONE notice the earliest lot is the act-by date and the latest
    lot the expiry date (deadlines.notice_entries reads every lot);
    same-publication twins keep the earliest date — the conservative
    choice when two sources say different things about one publication.
    A notice whose published date is no deadline at all (Prüfsystem
    validity end, 2099 placeholder) still counts as the newest word: its
    deadline is UNKNOWN with the anomaly named, never an older notice's
    date silently resurrected."""
    from datetime import timezone as _tz

    from app.tenders.deadlines import (
        notice_entries,
        notice_reference,
        state_from_entries,
    )
    notice_ids = set(session.execute(
        select(TenderCriterion.notice_id).where(
            TenderCriterion.procedure_id == procedure.id)).scalars())
    notice_ids.discard(None)
    if current is not None:
        notice_ids.add(current.id)
    if not notice_ids:
        return None
    floor = datetime.min.replace(tzinfo=_tz.utc)
    ceiling = datetime.max.replace(tzinfo=_tz.utc)
    best = best_key = None
    for other in session.execute(select(TenderNotice).where(
            TenderNotice.id.in_(notice_ids)).order_by(
            TenderNotice.id)).scalars():
        state = state_from_entries(notice_entries(other),
                                   notice_reference(other), other.title)
        if state is None:
            continue
        lastmod = None
        if "@" in (other.source_notice_id or ""):
            from app.tenders.kerndaten import _parse_dt
            lastmod = _parse_dt(other.source_notice_id.split("@", 1)[1])
        key = (other.publication_date or floor, lastmod or floor)
        if best is None or key > best_key or (
                key == best_key
                and (state.deadline or ceiling) < (best.deadline or ceiling)):
            best, best_key = state, key
    return best


def _apply_deadline(procedure, state) -> bool:
    """Write a DeadlineState onto the procedure; True when anything
    changed (the caller records the event)."""
    if state is None:
        return False
    before = (procedure.deadline, procedure.deadline_kind,
              procedure.deadline_latest, procedure.deadline_anomaly)
    procedure.deadline = state.deadline
    procedure.deadline_kind = state.kind
    procedure.deadline_latest = state.latest
    procedure.deadline_anomaly = state.anomaly
    return before != (state.deadline, state.kind, state.latest,
                      state.anomaly)


def _current_coverage(session, procedure, profile: dict, now: datetime,
                      stichtag_moved: bool):
    """Evidence coverage for a verdict recompute, never older than the
    procedure's deadlines: a stored match run was checked for the
    deadline of its day, and reusing it after a Fristerstreckung kept a
    certificate gedeckt that expires before the NEW deadline (and the
    verdict read '… liegen gültig vor ✓'). evidence.refresh_coverage
    re-matches deterministically (no LLM) when the deadlines moved or a
    status would differ today; the Nachweis-Check and the package read
    that new run. A signed-off package whose Nachweis set changed loses
    its sign-off — the human approved a different set — while a
    deadline is still open. Once every deadline has passed the upload
    either happened or cannot happen any more: withdrawing then only
    blocked recording the submission ('package_draft -> submitted' is
    no edge), so the sign-off stays and the event says why."""
    from app.tenders.deadlines import all_doors_closed
    from app.tenders.evidence import refresh_coverage
    result = refresh_coverage(session, procedure, profile, now,
                              stichtag_moved=stichtag_moved)
    if result.rerun is not None:
        coverage = result.coverage
        detail = {
            "trigger": ("deadline_recomputed" if result.rerun == "frist"
                        else "abweichung"),
            "gedeckt": coverage.gedeckt,
            "beschaffbar": coverage.beschaffbar,
            "fehlt": coverage.fehlt, "unklar": coverage.unklar}
        withdraw = False
        if result.changed:
            # the status under the row LOCK, after the new run is in:
            # the ready gate (main.py) reads the latest run under the
            # same lock, so a sign-off racing this run is either refused
            # there (stale manifest) or withdrawn here — the in-memory
            # status was read when the sweep began
            status = session.execute(select(TenderProcedure.status).where(
                TenderProcedure.id == procedure.id).with_for_update()
            ).scalar()
            if status == P.PACKAGE_READY.value:
                if all_doors_closed(procedure, now):
                    detail["freigabe"] = (
                        "bleibt — alle Fristen abgelaufen, das Paket "
                        "wurde zur Frist abgegeben oder nicht mehr")
                else:
                    withdraw = True
        record_event(session, procedure, ACTOR, "evidence_run", detail)
        if withdraw:
            transition(session, procedure, P.PACKAGE_DRAFT, ACTOR, {
                "reason": "Nachweis-Abgleich hat sich geändert (Frist "
                          "oder Nachweise) — Freigabe erlischt"})
    return result.coverage


def harvest_notice_criteria(session, notice: TenderNotice,
                            profile: dict | None = None) -> dict:
    """One notice -> its procedure + a fresh extraction_run of
    deterministic criterion rows. Returns run stats. Idempotent in
    effect: unchanged inputs produce an identical (new) run — rows are
    INSERT-only, the run id separates generations."""
    procedure = procedure_for_notice(session, notice, ACTOR)
    run = uuid.uuid4()
    stats = {"structured": 0, "notice_prose": 0,
             "criteria_in_documents": False}

    from app import rawstore
    from app.tenders.documents import eforms_archive_ref
    eforms_ref = eforms_archive_ref(notice)
    eforms_path = rawstore.resolve(eforms_ref)
    if eforms_path is not None and eforms_path.exists():
        # the deadline side of the same XML is read by _procedure_deadline
        # below (deadlines.notice_entries): DÖE carries NO deadline in its
        # CSV by design, the eForms XML does. The procedure is OUR entity;
        # the notice stays as published.
        eforms_bytes = eforms_path.read_bytes()
        parsed = parse_eforms_criteria(eforms_bytes)
        if parsed:
            stats["criteria_in_documents"] = parsed[
                "criteria_in_documents"]
            for criterion in parsed["criteria"]:
                session.add(TenderCriterion(
                    procedure_id=procedure.id, notice_id=notice.id,
                    extraction_run=run, **criterion))
                stats["structured"] += 1

    if notice.source == "doee":
        block = prose_criteria_block(_doee_purpose_text(notice))
        if block:
            session.add(TenderCriterion(
                procedure_id=procedure.id, notice_id=notice.id,
                extraction_run=run, family="sonstig", code=None,
                binds="bidder", verbatim_quote=block,
                description="Nachweis-Block aus der Bekanntmachung "
                            "(Freitext, ungetrennt)",
                source_tier="notice-prose", curable=None,
                extraction="deterministic"))
            stats["notice_prose"] += 1

    if stats["structured"] == 0 and stats["notice_prose"] == 0:
        # the tender_document kind='none' lesson: a notice that yields
        # zero criteria must still be MARKED done, or run_criteria
        # re-scans it forever and starves newer notices out of the
        # selection window. code 'none-found' = a finding of absence.
        session.add(TenderCriterion(
            procedure_id=procedure.id, notice_id=notice.id,
            extraction_run=run, family="sonstig", code="none-found",
            binds="bidder", verbatim_quote=None,
            description="keine Kriterien in strukturierten Quellen — "
                        "Vergabeunterlagen prüfen",
            source_tier="structured", curable=None,
            extraction="deterministic"))

    deadline_moved = _apply_deadline(
        procedure, _procedure_deadline(session, procedure, notice))

    record_event(session, procedure, ACTOR, "criteria_run", {
        "run": str(run), "notice": str(notice.id), **stats})
    if procedure.status == P.DISCOVERED.value:
        transition(session, procedure, P.SCREENED, ACTOR,
                   {"run": str(run)})
    if stats["criteria_in_documents"] \
            and procedure.status == P.SCREENED.value:
        transition(session, procedure, P.DOCS_PENDING, ACTOR,
                   {"reason": "Kriterien laut Bekanntmachung in den "
                              "Vergabeunterlagen"})

    # verdict on what is KNOWN — unread documents cap it at 'unknown'
    # inside the engine, the docs_pending trail stays in the events.
    # Evidence coverage from the latest match run rides along: a fresh
    # criteria run must not silently erase the Nachweis flags — and a
    # moved deadline re-matches it (a run is only valid for its Stichtag)
    profile = profile if profile is not None else load_profile()
    now = datetime.now(timezone.utc)
    session.flush()
    coverage = _current_coverage(session, procedure, profile, now,
                                 deadline_moved)
    verdict = assess_procedure(session, procedure, profile, coverage,
                               now=now)
    procedure.verdict = verdict.verdict
    procedure.verdict_reasons = verdict.reasons
    procedure.assessed_at = now
    record_event(session, procedure, ACTOR, "verdict", {
        "verdict": verdict.verdict, "run": str(run)})
    if procedure.status in (P.SCREENED.value, P.DOCS_PENDING.value,
                            P.ASSESSED.value):
        transition(session, procedure, P.ASSESSED, ACTOR,
                   {"verdict": verdict.verdict})
    return stats


def run_llm_criteria(session, limit: int = 20,
                     model: str | None = None,
                     prompt_version: int | None = None,
                     notice_ids: list | None = None) -> dict:
    """The tender pipeline's LLM call point (T4d, eval-gated): split
    stored UNSPLIT prose criteria blocks (notice-prose 'sonstig' rows
    from the DÖE heading scan — later also document texts) into
    per-criterion rows. A new extraction_run per notice; the
    deterministic rows stay untouched (INSERT-only, latest run
    authoritative). Only runs when the configured pack has a scores.json
    entry — the CI eval gate applies to call points, this guard applies
    it at runtime too."""
    from sqlalchemy.orm import aliased

    from app.llm import LlmCallFailed
    from app.tenders.llm_extract import CriteriaInvalid, extract_criteria

    split = aliased(TenderCriterion)
    blocks = session.execute(select(TenderCriterion).where(
        TenderCriterion.source_tier == "notice-prose",
        TenderCriterion.extraction == "deterministic",
        TenderCriterion.family == "sonstig",
        TenderCriterion.verbatim_quote.is_not(None),
        # already-split notices excluded IN SQL, before the limit: the
        # Python done-check alone meant that once `limit` blocks were
        # split, the window was full of finished work and newer blocks
        # were never reached. Filter out NULL notice_id so SQL NOT IN
        # never evaluates to UNKNOWN for every row.
        TenderCriterion.notice_id.not_in(select(split.notice_id).where(
            split.extraction == "llm",
            split.document_id.is_(None),
            split.notice_id.is_not(None))),
        # optional narrowing: one operator-chosen notice, or a test's own
        TenderCriterion.notice_id.in_(notice_ids) if notice_ids is not None
        else true(),
    ).order_by(TenderCriterion.created_at).limit(limit)).scalars().all()
    processed_notices: set[uuid.UUID] = set()
    stats = {"blocks": 0, "criteria": 0, "failed": 0}
    profile = load_profile()
    for block in blocks:
        if block.notice_id in processed_notices:
            continue
        stats["blocks"] += 1
        run = uuid.uuid4()
        try:
            result = extract_criteria(session, block.verbatim_quote,
                                      model=model,
                                      prompt_version=prompt_version)
        except (CriteriaInvalid, LlmCallFailed) as exc:
            stats["failed"] += 1
            logger.warning("assess-llm: %s: %s", block.notice_id, exc)
            session.commit()      # llm_call rows survive the failure
            continue
        session.commit()          # observability before payload commit
        processed_notices.add(block.notice_id)
        for criterion in result.criteria:
            session.add(TenderCriterion(
                procedure_id=block.procedure_id,
                notice_id=block.notice_id,
                extraction_run=run, family=criterion.family,
                code=None, binds=criterion.binds,
                verbatim_quote=criterion.verbatim_quote,
                description=criterion.summary,
                source_tier="notice-prose", curable=criterion.curable,
                extraction="llm", confidence=criterion.confidence))
            stats["criteria"] += 1
        if not result.criteria:
            # Same none-found lesson as the deterministic tier above: a
            # split that legitimately yields NOTHING wrote no row, so the
            # notice never entered `done` and every later --llm run
            # re-sent the identical block to the model — unbounded repeat
            # spend, and those blocks occupied the batch window forever.
            session.add(TenderCriterion(
                procedure_id=block.procedure_id,
                notice_id=block.notice_id,
                extraction_run=run, family="sonstig", code="none-found",
                binds="bidder", verbatim_quote=None,
                description="LLM-Aufteilung ergab keine Kriterien in "
                            "diesem Freitext-Block",
                source_tier="notice-prose", curable=None,
                extraction="llm"))
        procedure = session.get(TenderProcedure, block.procedure_id)
        if procedure is not None:
            record_event(session, procedure, ACTOR, "criteria_llm_run", {
                "run": str(run), "notice": str(block.notice_id),
                "criteria": len(result.criteria)})
            # The split supersedes the unsplit block, so the stored
            # verdict was derived from rows that no longer count — the
            # document path recomputed, this one did not. Stale coverage
            # comes back as None here, so the token scans re-run.
            session.flush()
            from app.tenders.evidence import coverage_from_rows
            verdict = assess_procedure(
                session, procedure, profile,
                coverage_from_rows(session, procedure))
            procedure.verdict = verdict.verdict
            procedure.verdict_reasons = verdict.reasons
            procedure.assessed_at = datetime.now(timezone.utc)
            record_event(session, procedure, ACTOR, "verdict", {
                "verdict": verdict.verdict, "run": str(run),
                "trigger": "llm_split"})
        session.flush()
    return stats


MAX_DOC_TEXT_CHARS = 40_000   # criteria sections sit early; a truncated
                              # read is recorded in the event detail


def authoritative_criteria(session, procedure) -> list[TenderCriterion]:
    """THE criterion set a verdict/evidence run works on. Criteria are
    INSERT-only and generational, but runs come from DIFFERENT sources
    (notice-deterministic, notice-LLM split, one per document): taking
    the globally newest run would let a document run shadow the notice
    tier entirely. Authoritative = per source group (notice_id,
    document_id, extraction) the LATEST extraction_run, unioned — plus
    one supersession rule: a deterministic UNSPLIT prose block ('sonstig'
    notice-prose) is dropped once an LLM split exists for its notice,
    and none-found markers are dropped once ANY substantive criterion
    exists for the procedure."""
    rows = session.execute(select(TenderCriterion).where(
        TenderCriterion.procedure_id == procedure.id,
    ).order_by(TenderCriterion.created_at)).scalars().all()
    if not rows:
        return []
    latest_run: dict[tuple, uuid.UUID] = {}
    newest: dict[tuple, tuple] = {}
    for row in rows:
        group = (row.notice_id, row.document_id, row.extraction)
        # run id as tiebreaker: same-second inserts must pick the same
        # winner on every call (determinism mandate)
        marker = (row.created_at, str(row.extraction_run))
        if group not in newest or marker >= newest[group]:
            newest[group] = marker
            latest_run[group] = row.extraction_run
    keep = [r for r in rows
            if latest_run[(r.notice_id, r.document_id,
                           r.extraction)] == r.extraction_run]
    llm_notices = {r.notice_id for r in keep if r.extraction == "llm"
                   and r.document_id is None}
    keep = [r for r in keep
            if not (r.extraction == "deterministic"
                    and r.source_tier == "notice-prose"
                    and r.family == "sonstig"
                    and r.notice_id in llm_notices)]
    # none-found markers drop PER NOTICE (a twin's substantive criteria
    # must not silence another notice's unread-documents marker), and
    # only when that notice has substantive rows of its own
    notices_with_substance = {r.notice_id for r in keep
                              if r.code != "none-found"}
    keep = [r for r in keep
            if not (r.code == "none-found"
                    and r.notice_id in notices_with_substance)]
    # one requirement, one row: a DE procedure above the EU threshold is
    # published on TED AND DÖE from the same eForms XML (twin notices,
    # one procedure), and a corrigendum republishes unchanged criteria —
    # each copy became its own Nachweis-Check line and doubled the fehlt/
    # prüfen counts in the verdict. Identical content keeps its OLDEST
    # row (stable as new copies arrive); differing text always survives,
    # and none-found markers keep their per-notice meaning.
    seen: set[tuple] = set()
    unique = []
    for row in keep:
        if row.code != "none-found":
            key = _criterion_content_key(row)
            if key in seen:
                continue
            seen.add(key)
        unique.append(row)
    return unique


def _criterion_content_key(row) -> tuple:
    """Same demand = same key. A coded (eForms) criterion is identified by
    its code — pre-1.12 exclusion codes folded onto their exg-* successor
    — plus the buyer's own text; its description is the codelist LABEL,
    which differs between SDK generations for the same code."""
    from app.tenders.codelists import EXCLUSION_GROUND_SUCCESSOR

    def norm(text):
        return " ".join((text or "").split()).casefold()
    code = EXCLUSION_GROUND_SUCCESSOR.get(row.code, row.code)
    return (row.family, row.binds, code, row.source_tier,
            row.extraction, row.curable, norm(row.verbatim_quote),
            "" if code else norm(row.description))


def _strike_document(session, document, note: str, reason: str) -> None:
    """Record a text/LLM failure strike on a document so poison PDFs
    eventually stop burning spend."""
    document.note = f"{note} · {reason}" if note else reason
    session.commit()


def _process_criteria_doc(
    session, document, profile, stats: dict, *,
    model: str | None = None, prompt_version: int | None = None,
) -> None:
    """Parse one criteria PDF, run eval-gated LLM extraction, write criterion
    rows inside a savepoint, and recompute the procedure verdict."""
    from pathlib import Path as _Path

    from app import rawstore
    from app.llm import LlmCallFailed
    from app.parsing import parse_pdf
    from app.tenders.evidence import coverage_from_rows
    from app.tenders.llm_extract import CriteriaInvalid, extract_criteria

    note = document.note or ""
    if note.count("fehlgeschlagen") >= 3:
        return  # bounded: a poison PDF must not burn spend
    path = rawstore.resolve(document.local_path) or _Path("")
    if not path.exists():
        logger.warning(
            "assess-docs: %s: file missing (%s), retried next run",
            document.filename, document.local_path,
        )
        return
    notice = session.get(TenderNotice, document.notice_id)
    if notice is None or not notice.relevant:
        return
    stats["documents"] += 1
    try:
        text, parser = parse_pdf(path.read_bytes())
    except Exception as exc:
        stats["failed"] += 1
        logger.warning(
            "assess-docs: %s: PDF text extraction failed: %s",
            document.filename, exc,
        )
        _strike_document(session, document, note, "text-fehlgeschlagen")
        return
    truncated = len(text) > MAX_DOC_TEXT_CHARS
    if truncated:
        stats["truncated"] += 1
        text = text[:MAX_DOC_TEXT_CHARS]
    if not text.strip():
        logger.warning(
            "assess-docs: %s: no extractable text (%s)",
            document.filename, parser,
        )
        stats["failed"] += 1
        _strike_document(session, document, note, "text-fehlgeschlagen")
        return
    run = uuid.uuid4()
    try:
        result = extract_criteria(
            session, text, model=model, prompt_version=prompt_version
        )
    except (CriteriaInvalid, LlmCallFailed) as exc:
        stats["failed"] += 1
        logger.warning("assess-docs: %s: %s", document.filename, exc)
        _strike_document(session, document, note, "llm-fehlgeschlagen")
        return
    session.commit()  # observability before payload
    try:
        # per-document containment for paid payload writes
        with session.begin_nested():
            procedure = procedure_for_notice(session, notice, ACTOR)
            rows = list(result.criteria)
            for criterion in rows:
                session.add(TenderCriterion(
                    procedure_id=procedure.id, notice_id=notice.id,
                    document_id=document.id, extraction_run=run,
                    family=criterion.family, code=None,
                    binds=criterion.binds,
                    verbatim_quote=criterion.verbatim_quote,
                    description=criterion.summary,
                    source_tier="document",
                    curable=criterion.curable,
                    extraction="llm",
                    confidence=criterion.confidence))
                stats["criteria"] += 1
            if not rows:
                session.add(TenderCriterion(
                    procedure_id=procedure.id, notice_id=notice.id,
                    document_id=document.id, extraction_run=run,
                    family="sonstig", code="none-found",
                    binds="bidder", verbatim_quote=None,
                    description="keine Teilnahmekriterien im Dokument gefunden",
                    source_tier="document", curable=None,
                    extraction="llm", confidence=None))
            record_event(session, procedure, ACTOR, "criteria_doc_run", {
                "run": str(run),
                "document": str(document.id),
                "parser": parser,
                "truncated": truncated,
                "criteria": len(rows),
            })
            coverage = coverage_from_rows(session, procedure)
            verdict = assess_procedure(session, procedure, profile, coverage)
            procedure.verdict = verdict.verdict
            procedure.verdict_reasons = verdict.reasons
            procedure.assessed_at = datetime.now(timezone.utc)
    except Exception as exc:
        stats["failed"] += 1
        logger.warning(
            "assess-docs: %s: payload write failed: %s",
            document.filename, exc,
        )
    session.flush()


def run_llm_criteria_docs(session, limit: int = 10,
                          model: str | None = None,
                          prompt_version: int | None = None,
                          notice_ids: list | None = None) -> dict:
    """T5a: the AT/document tier's feed — downloaded criteria PDFs
    (fmt='pdf', filename-gated at unpack) -> text (the quote pipeline's
    pdfplumber+OCR stack) -> the QUALIFIED tender_extract pack ->
    criterion rows with source_tier='document'. Operator-triggered
    (never silent LLM spend); idempotent per document via existing LLM
    rows; per-document containment."""
    from sqlalchemy import or_

    from app.models import TenderDocument

    done = select(TenderCriterion.document_id).where(
        TenderCriterion.document_id.is_not(None),
        TenderCriterion.extraction == "llm")
    documents = session.execute(select(TenderDocument).where(
        TenderDocument.kind == "file",
        TenderDocument.fmt == "pdf",
        TenderDocument.id.not_in(done),
        or_(TenderDocument.note.is_(None),
            TenderDocument.note.not_like(
                "%fehlgeschlagen%fehlgeschlagen%fehlgeschlagen%")),
        TenderDocument.notice_id.in_(select(TenderNotice.id).where(
            TenderNotice.relevant.is_(True))),
        TenderDocument.notice_id.in_(notice_ids) if notice_ids is not None
        else true(),
    ).order_by(TenderDocument.created_at).limit(limit)
    ).scalars().all()
    stats = {"documents": 0, "criteria": 0, "failed": 0, "truncated": 0}
    profile = load_profile()
    for document in documents:
        _process_criteria_doc(
            session, document, profile, stats,
            model=model, prompt_version=prompt_version,
        )
    return stats


def run_criteria(session, limit: int = 200) -> dict:
    """Harvest criteria for relevant competition notices that have no
    criterion rows yet. Per-notice containment; the caller commits."""
    with_criteria = select(TenderCriterion.notice_id).where(
        TenderCriterion.notice_id.is_not(None)).distinct()
    notices = session.execute(select(TenderNotice).where(
        TenderNotice.relevant.is_(True),
        TenderNotice.notice_type == "competition",
        TenderNotice.id.not_in(with_criteria),
    ).order_by(TenderNotice.created_at).limit(limit)).scalars().all()
    stats = {"notices": 0, "structured": 0, "notice_prose": 0,
             "docs_pending": 0, "failed": 0}
    profile = load_profile()
    for notice in notices:
        try:
            with session.begin_nested():
                one = harvest_notice_criteria(session, notice, profile)
            stats["notices"] += 1
            stats["structured"] += one["structured"]
            stats["notice_prose"] += one["notice_prose"]
            stats["docs_pending"] += one["criteria_in_documents"]
        except Exception as exc:
            stats["failed"] += 1
            logger.warning(
                "assess: %s:%s criteria run failed: %s",
                notice.source, notice.source_notice_id, exc,
            )
    return stats


# -------------------------------------------------- daily re-assessment

# a procedure the engine still re-evaluates: everything but the two
# states nothing follows from (the upload happened / the file is shut)
OPEN_STATUSES = (P.DISCOVERED, P.SCREENED, P.DOCS_PENDING, P.ASSESSED,
                 P.EXPIRED, P.DECIDED_BID, P.DECIDED_PASS,
                 P.PACKAGE_DRAFT, P.PACKAGE_READY)
# only the engine's own pre-decision states expire: a human decision
# (bid arc, pass) is never overridden — the bid arc gets reminders
EXPIRABLE = (P.SCREENED, P.DOCS_PENDING, P.ASSESSED)


def refresh_procedure(session, procedure: TenderProcedure,
                      profile: dict | None = None,
                      now: datetime | None = None) -> dict:
    """Deterministic re-assessment of ONE procedure against NOW: deadline
    recomputed from its notices (newest-publication rule, every lot),
    verdict recomputed with the latest evidence coverage, expiry applied.
    Events only on change — a daily run over an unchanged procedure adds
    no trail noise. Caller owns the commit."""
    now = now or datetime.now(timezone.utc)
    profile = profile if profile is not None else load_profile()
    out = {"deadline_changed": False, "verdict_changed": False,
           "expired": False, "reopened": False}

    if _apply_deadline(procedure, _procedure_deadline(session, procedure)):
        out["deadline_changed"] = True
        record_event(session, procedure, ACTOR, "deadline_recomputed", {
            "deadline": (procedure.deadline.isoformat()
                         if procedure.deadline else None),
            "deadline_kind": procedure.deadline_kind,
            "deadline_latest": (procedure.deadline_latest.isoformat()
                                if procedure.deadline_latest else None),
            "anomaly": procedure.deadline_anomaly})

    # a moved deadline moves the Stichtag the stored evidence run was
    # checked for: re-match (deterministic, INSERT-only) before the
    # verdict reads it — never carry a gedeckt past its instant
    coverage = _current_coverage(session, procedure, profile, now,
                                 out["deadline_changed"])
    verdict = assess_procedure(session, procedure, profile, coverage,
                               now=now)
    if (verdict.verdict, verdict.reasons) != (procedure.verdict,
                                              procedure.verdict_reasons):
        out["verdict_changed"] = True
        procedure.verdict = verdict.verdict
        procedure.verdict_reasons = verdict.reasons
        record_event(session, procedure, ACTOR, "verdict", {
            "verdict": verdict.verdict, "trigger": "reassess"})
    procedure.assessed_at = now

    # expiry = EVERY door closed (the last lot), provably: an anomaly
    # means some published date is no deadline, so nothing is inferred
    from app.tenders.deadlines import all_doors_closed, last_door
    last = last_door(procedure)
    all_passed = all_doors_closed(procedure, now)
    if all_passed and procedure.status in EXPIRABLE:
        transition(session, procedure, P.EXPIRED, ACTOR, {
            "reason": "alle Fristen verstrichen ohne Bietentscheidung",
            "deadline_latest": last.isoformat()})
        out["expired"] = True
    elif not all_passed and procedure.status == P.EXPIRED.value:
        # a Fristerstreckung (or a corrected date) reopened the door
        transition(session, procedure, P.ASSESSED, ACTOR, {
            "reason": "Frist wieder offen oder nicht mehr belegt "
                      "(Fristerstreckung/Korrektur)",
            "deadline_latest": last.isoformat() if last else None})
        out["reopened"] = True
    return out


def reassess_open(session, profile: dict | None = None,
                  now: datetime | None = None,
                  limit: int | None = None,
                  procedure_ids: list | None = None) -> dict:
    """The daily chain's re-assessment stage (and the --reassess CLI):
    every open procedure, deterministic order, per-procedure savepoint —
    one broken procedure must not roll back the others. Caller commits.
    procedure_ids narrows the sweep (operator precision, tests)."""
    now = now or datetime.now(timezone.utc)
    profile = profile if profile is not None else load_profile()
    query = select(TenderProcedure).where(
        TenderProcedure.status.in_([s.value for s in OPEN_STATUSES]),
        TenderProcedure.id.in_(procedure_ids) if procedure_ids is not None
        else true(),
    ).order_by(TenderProcedure.created_at, TenderProcedure.id)
    if limit:
        query = query.limit(limit)
    stats = {"procedures": 0, "deadline_changed": 0, "verdict_changed": 0,
             "expired": 0, "reopened": 0, "failed": 0}
    for procedure in session.execute(query).scalars().all():
        try:
            with session.begin_nested():
                one = refresh_procedure(session, procedure, profile, now)
            stats["procedures"] += 1
            for key in ("deadline_changed", "verdict_changed", "expired",
                        "reopened"):
                stats[key] += one[key]
        except Exception as exc:
            stats["failed"] += 1
            logger.warning(
                "reassess: %s failed: %s", procedure.procedure_key, exc
            )
    return stats
