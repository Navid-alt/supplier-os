"""T4 procedure lifecycle: the graph properties that make the human
gate structural, twin folding, founding events, verdict engine rules,
and the assess livelock marker — DB-backed guards."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

from app.db import SessionLocal, engine
from app.models import TenderCriterion, TenderEvent, TenderNotice, TenderProcedure
from app.tenders import procedure as machine
from app.tenders.gonogo import assess_procedure

try:
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

pytestmark = pytest.mark.skipif(not DB, reason="no database reachable")

MARK = "t4test"


@pytest.fixture()
def session(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    s = SessionLocal()
    yield s
    s.rollback()
    procedures = s.execute(select(TenderProcedure.id).where(
        TenderProcedure.procedure_key.like(f"{MARK}%"))).scalars().all()
    if procedures:
        s.query(TenderCriterion).filter(
            TenderCriterion.procedure_id.in_(procedures)).delete(
            synchronize_session=False)
        s.query(TenderEvent).filter(
            TenderEvent.procedure_id.in_(procedures)).delete(
            synchronize_session=False)
        s.query(TenderProcedure).filter(
            TenderProcedure.id.in_(procedures)).delete(
            synchronize_session=False)
    s.query(TenderNotice).filter(
        TenderNotice.source_notice_id.like(f"{MARK}%")).delete(
        synchronize_session=False)
    s.commit()
    s.close()


def _notice(session, **overrides):
    values = {
        "source": "ted",
        "source_notice_id": f"{MARK}-{uuid.uuid4().hex[:10]}",
        "procedure_id": f"{MARK}-proc-{uuid.uuid4().hex[:8]}",
        "notice_type": "competition", "title": "Lieferung Absperrklappen",
        "buyer_name": "Testwerke", "buyer_country": "DE",
        "cpv_codes": [], "relevance_score": 1.0,
        "relevance_reasons": "test", "relevant": True,
    }
    values.update(overrides)
    notice = TenderNotice(**values)
    session.add(notice)
    session.flush()
    return notice


def test_bid_decision_is_human_only_structurally(session):
    notice = _notice(session)
    procedure = machine.procedure_for_notice(session, notice, "worker:t")
    machine.transition(session, procedure, machine.P.SCREENED, "worker:t")
    machine.transition(session, procedure, machine.P.ASSESSED, "worker:t")
    with pytest.raises(machine.HumanRequired):
        machine.transition(session, procedure, machine.P.DECIDED_BID,
                           "Worker:tender_assess")   # case-insensitive
    machine.transition(session, procedure, machine.P.DECIDED_BID,
                       "reviewer@example.com")
    assert procedure.status == "decided_bid"


def test_illegal_edges_raise_and_events_accumulate(session):
    notice = _notice(session)
    procedure = machine.procedure_for_notice(session, notice, "worker:t")
    with pytest.raises(machine.IllegalTransition):
        machine.transition(session, procedure, machine.P.DECIDED_BID,
                           "reviewer@example.com")   # discovered -> bid
    machine.transition(session, procedure, machine.P.SCREENED, "worker:t")
    events = session.execute(select(TenderEvent).where(
        TenderEvent.procedure_id == procedure.id)).scalars().all()
    assert [e.event for e in events] == ["founded", "transition"]
    assert events[0].to_status == "discovered"


def test_cross_source_twin_joins_originals_procedure(session):
    original = _notice(session, source="ted")
    twin = _notice(session, source="doee",
                   procedure_id=original.procedure_id)
    twin.cross_source_duplicate_of = original.id
    session.flush()
    p1 = machine.procedure_for_notice(session, original, "worker:t")
    p2 = machine.procedure_for_notice(session, twin, "worker:t")
    assert p1.id == p2.id


def test_procedure_key_without_source_procedure_id_is_notice_scoped(
        session):
    notice = _notice(session, procedure_id=None)
    procedure = machine.procedure_for_notice(session, notice, "worker:t")
    assert procedure.procedure_key == f"notice:{notice.id}"


# ------------------------------------------------------------- go/no-go

def _procedure_with_criteria(session, texts, deadline_days=30):
    notice = _notice(session)
    procedure = machine.procedure_for_notice(session, notice, "worker:t")
    procedure.deadline = datetime.now(timezone.utc) + timedelta(
        days=deadline_days)
    run = uuid.uuid4()
    for quote in texts:
        session.add(TenderCriterion(
            procedure_id=procedure.id, notice_id=notice.id,
            extraction_run=run, family="eignung-technisch",
            code=None, binds="bidder", verbatim_quote=quote,
            description=None, source_tier="structured", curable=None,
            extraction="deterministic"))
    session.flush()
    return procedure


def test_verdict_unknown_on_unfilled_profile_never_a_guess(session):
    procedure = _procedure_with_criteria(
        session, ["Zertifikat nach DIN EN ISO 9001 vorzulegen."])
    verdict = assess_procedure(session, procedure, {
        "certs": [], "pq_registers": [], "manufacturer_certs": {}})
    assert verdict.verdict == "unknown"
    assert "ISO 9001" in verdict.reasons


def test_verdict_no_go_with_named_escape_hatch(session):
    procedure = _procedure_with_criteria(
        session, ["Zertifikat nach DIN EN ISO 9001 vorzulegen."])
    verdict = assess_procedure(session, procedure, {
        "certs": ["EN 1090"], "pq_registers": [],
        "qes_available": True, "manufacturer_certs": {}})
    assert verdict.verdict == "no-go"
    assert "gleichwertige" in verdict.reasons   # § 49 VgV escape hatch


def test_verdict_deadline_passed_is_no_go(session):
    procedure = _procedure_with_criteria(
        session, ["Referenzen sind vorzulegen."], deadline_days=-3)
    verdict = assess_procedure(session, procedure, {"certs": [],
                               "manufacturer_certs": {}})
    assert verdict.verdict == "no-go"
    assert "Frist abgelaufen" in verdict.reasons


def test_verdict_go_when_nothing_blocks(session):
    procedure = _procedure_with_criteria(
        session, ["Der Bieter benennt einen Ansprechpartner."])
    verdict = assess_procedure(session, procedure, {
        "certs": ["ISO 9001"], "pq_registers": ["AVPQ"],
        "qes_available": True, "russia_declaration_clean": True,
        "manufacturer_certs": {}})
    assert verdict.verdict == "go"


# ------------------------------------------------------- LLM split wiring

def test_llm_split_writes_rows_and_is_idempotent(session, monkeypatch):
    """run_llm_criteria: prose block -> per-criterion rows in a new
    extraction_run; a notice with an existing LLM run is never re-split
    (the qualified extract_criteria itself is eval-gated live)."""
    from app.tenders.assess import run_llm_criteria
    from app.tenders.llm_extract import CriteriaExtraction, ExtractedCriterion

    notice = _notice(session, source="doee")
    procedure = machine.procedure_for_notice(session, notice, "worker:t")
    run = uuid.uuid4()
    session.add(TenderCriterion(
        procedure_id=procedure.id, notice_id=notice.id,
        extraction_run=run, family="sonstig", code=None, binds="bidder",
        verbatim_quote="Verlangte Nachweise: Handelsregisterauszug.",
        description="Nachweis-Block", source_tier="notice-prose",
        curable=None, extraction="deterministic"))
    session.flush()

    calls = {"n": 0}

    def fake_extract(sess, text, model=None, prompt_version=None):
        calls["n"] += 1
        return CriteriaExtraction(criteria=[ExtractedCriterion(
            family="eignung-befugt", binds="bidder",
            verbatim_quote="Handelsregisterauszug",
            summary="HR-Auszug", curable=None, confidence=0.97)])

    import app.tenders.llm_extract as llm_mod
    monkeypatch.setattr(llm_mod, "extract_criteria", fake_extract)

    stats = run_llm_criteria(session, limit=10)
    assert stats == {"blocks": 1, "criteria": 1, "failed": 0}
    rows = session.execute(select(TenderCriterion).where(
        TenderCriterion.notice_id == notice.id,
        TenderCriterion.extraction == "llm")).scalars().all()
    assert len(rows) == 1
    assert rows[0].family == "eignung-befugt"
    assert rows[0].confidence == 0.97

    again = run_llm_criteria(session, limit=10)
    assert again["blocks"] == 0          # idempotent per notice
    assert calls["n"] == 1


def test_procedure_status_vocabulary_pinned():
    """models.TENDER_PROCEDURE_STATUSES and procedure.P must stay in
    sync — the inquiry-machine discipline (a CHECK constraint the
    machine does not know about invents un-enterable states)."""
    from app.models import TENDER_PROCEDURE_STATUSES
    assert set(TENDER_PROCEDURE_STATUSES) == {s.value for s in machine.P}
    for source, targets in machine.ALLOWED.items():
        assert source in machine.P
        for target in targets:
            assert target in machine.P


def test_kerndaten_buyer_local_reference_never_merges_two_buyers(session):
    """Kerndaten's procedure_id is the buyer's OWN file number
    ("2026-001") — two buyers reusing it merged unrelated tenders into
    one procedure, and a foreign buyer's result notice with the same
    reference fired a won/lost proposal on our live bid."""
    from app.models import TenderNotice
    from app.tenders.procedure import procedure_key_for

    wien = TenderNotice(
        source="kerndaten", source_notice_id="w:1", procedure_id="2026-001",
        notice_type="competition", title="Absperrklappen",
        buyer_name="Stadt Wien", relevant=True)
    linz = TenderNotice(
        source="kerndaten", source_notice_id="l:1", procedure_id="2026-001",
        notice_type="result", title="Pumpen",
        buyer_name="Stadt Linz", relevant=True)
    assert procedure_key_for(wien) != procedure_key_for(linz)

    # registry-unique sources stay unscoped — twins keep joining
    ted = TenderNotice(
        source="ted", source_notice_id="t:1", procedure_id="123456-2026",
        notice_type="competition", title="x", buyer_name="A", relevant=True)
    assert procedure_key_for(ted) == "123456-2026"


def test_every_bid_decision_edge_is_human_only():
    """Ratified T4-D4: the bid decision is a HUMAN-ONLY edge. Every
    transition INTO decided_bid/decided_pass must be gated — the
    package_draft -> decided_pass edge was not, so a worker actor could
    abandon a bid whose package was already being assembled."""
    from app.tenders.procedure import ALLOWED, HUMAN_ONLY, P

    decision_edges = {(src, dst) for src, targets in ALLOWED.items()
                      for dst in targets
                      if dst in (P.DECIDED_BID, P.DECIDED_PASS)}
    ungated = decision_edges - HUMAN_ONLY
    assert ungated == set(), f"ungated bid decisions: {sorted(ungated)}"


def test_worker_cannot_abandon_a_package_in_assembly(session):
    """The concrete case behind the graph property."""
    from app.models import TenderNotice
    from app.tenders import procedure as machine

    notice = TenderNotice(
        source="ted", source_notice_id=f"gate-{uuid.uuid4().hex[:8]}",
        procedure_id=f"gate-p-{uuid.uuid4().hex[:8]}",
        notice_type="competition", title="Klappen", buyer_name="Amt",
        buyer_country="DE", cpv_codes=[], relevance_score=1.0,
        relevance_reasons="test", relevant=True)
    session.add(notice)
    session.flush()
    procedure = machine.procedure_for_notice(session, notice, "worker:t")
    for to, actor in ((machine.P.SCREENED, "worker:t"),
                      (machine.P.ASSESSED, "worker:t"),
                      (machine.P.DECIDED_BID, "chef@example.com"),
                      (machine.P.PACKAGE_DRAFT, "worker:t")):
        machine.transition(session, procedure, to, actor=actor)

    with pytest.raises(machine.HumanRequired):
        machine.transition(session, procedure, machine.P.DECIDED_PASS,
                        actor="worker:tender_poll")
    session.rollback()


def test_empty_llm_split_is_marked_done_not_rebilled(session, monkeypatch):
    """A split that legitimately yields NOTHING wrote no row, so the
    notice never entered the done-set and every later --llm run re-sent
    the identical block to the model — unbounded repeat spend, and the
    block occupied the batch window forever."""
    from app.tenders.assess import run_llm_criteria
    from app.tenders.llm_extract import CriteriaExtraction

    notice = _notice(session, source="doee")
    procedure = machine.procedure_for_notice(session, notice, "worker:t")
    session.add(TenderCriterion(
        procedure_id=procedure.id, notice_id=notice.id,
        extraction_run=uuid.uuid4(), family="sonstig", code=None,
        binds="bidder",
        verbatim_quote="Allgemeine Hinweise ohne Nachweisforderung.",
        description="Nachweis-Block", source_tier="notice-prose",
        curable=None, extraction="deterministic"))
    session.commit()

    calls = {"n": 0}

    def empty_split(*args, **kwargs):
        calls["n"] += 1
        return CriteriaExtraction(criteria=[])

    monkeypatch.setattr("app.tenders.llm_extract.extract_criteria",
                        empty_split)
    stats = run_llm_criteria(session, limit=10, notice_ids=[notice.id])
    assert calls["n"] == 1 and stats["blocks"] == 1
    session.commit()

    # the second run must NOT bill the model again
    stats = run_llm_criteria(session, limit=10, notice_ids=[notice.id])
    assert calls["n"] == 1, "empty split was re-sent to the model"
    assert stats["blocks"] == 0


def test_docs_cap_survives_the_move_to_assessed(session):
    """The harvest passes THROUGH docs_pending and ends at assessed in
    the same call, so every later recompute saw 'assessed' and dropped
    the 'criteria unread in the Vergabeunterlagen' cap — a notice whose
    criteria all live in the documents could read 'go'. The harvest's
    own criteria_run event is the durable signal."""
    procedure = _procedure_with_criteria(
        session, ["Der Bieter benennt einen Ansprechpartner."])
    machine.record_event(session, procedure, "worker:t", "criteria_run",
                         {"criteria_in_documents": True})
    machine.transition(session, procedure, machine.P.SCREENED, "worker:t")
    machine.transition(session, procedure, machine.P.ASSESSED, "worker:t")
    profile = {"certs": ["ISO 9001"], "pq_registers": ["AVPQ"],
               "qes_available": True, "russia_declaration_clean": True,
               "manufacturer_certs": {}}
    verdict = assess_procedure(session, procedure, profile)
    assert verdict.verdict == "unknown"
    assert "ungelesen in den" in verdict.reasons

    # once a document-tier criterion exists, the cap lifts
    notice_id = next(iter({c.notice_id for c in session.query(
        TenderCriterion).filter_by(procedure_id=procedure.id)}))
    session.add(TenderCriterion(
        procedure_id=procedure.id, notice_id=notice_id,
        extraction_run=uuid.uuid4(), family="formal", code=None,
        binds="bidder", verbatim_quote="Angebot in deutscher Sprache.",
        description=None, source_tier="document", curable=None,
        extraction="llm"))
    session.flush()
    verdict = assess_procedure(session, procedure, profile)
    assert "ungelesen in den" not in verdict.reasons


def test_nachforderung_flag_needs_both_words_in_one_criterion(session):
    """The joined text paired a §§ 123/124 'werden ausgeschlossen' with
    a § 56 VgV 'Nachforderung im Ermessen' from ANOTHER criterion and
    told the reviewer the opposite of the truth."""
    profile = {"certs": ["ISO 9001"], "pq_registers": ["AVPQ"],
               "qes_available": True, "russia_declaration_clean": True,
               "manufacturer_certs": {}}
    procedure = _procedure_with_criteria(session, [
        "Unternehmen nach §§ 123, 124 GWB werden von der Vergabe "
        "ausgeschlossen.",
        "Eine Nachforderung fehlender Unterlagen erfolgt nach § 56 VgV "
        "im Ermessen der Vergabestelle."])
    assert "Nachforderung ausgeschlossen" not in assess_procedure(
        session, procedure, profile).reasons

    really = _procedure_with_criteria(session, [
        "Eine Nachforderung von Unterlagen ist ausgeschlossen."])
    assert "Nachforderung ausgeschlossen" in assess_procedure(
        session, really, profile).reasons


def test_unreadable_criteria_pdf_strikes_out_and_leaves_the_window(
        session, tmp_path, monkeypatch):
    """A PDF whose text extraction failed left no trail: it was re-read
    (and re-OCR'd) on every run, and the 3-strike bound ran in Python
    AFTER .limit(), so poison PDFs held the batch window forever."""
    from app.models import TenderDocument
    from app.tenders import assess

    monkeypatch.setattr("app.tenders.llm_extract.extract_criteria",
                        lambda *a, **k: pytest.fail("LLM must not run"))
    notice = _notice(session)
    target = tmp_path / "tenders" / "documents" / "kaputt.pdf"
    target.parent.mkdir(parents=True)
    target.write_bytes(b"this is not a pdf at all")
    document = TenderDocument(notice_id=notice.id, kind="file", fmt="pdf",
                              filename="kaputt.pdf",
                              local_path="tenders/documents/kaputt.pdf")
    session.add(document)
    session.commit()
    try:
        for _ in range(3):
            assess.run_llm_criteria_docs(session, limit=500,
                                         notice_ids=[notice.id])
        session.refresh(document)
        assert document.note.count("fehlgeschlagen") == 3
        stats = assess.run_llm_criteria_docs(session, limit=500,
                                             notice_ids=[notice.id])
        assert stats["documents"] == 0          # excluded IN SQL now
    finally:
        session.query(TenderDocument).filter_by(
            notice_id=notice.id).delete()
        session.commit()


def _archived_notice(session, tmp_path, fixture, **overrides):
    """A notice whose raw archive is a real eForms fixture (at_eforms)."""
    import pathlib as _pathlib

    from app.tenders import at_eforms
    payload = (_pathlib.Path(__file__).parent / "fixtures" / "tenders"
               / fixture).read_bytes()
    record = at_eforms.parse_notice(payload, f"{MARK}-{uuid.uuid4().hex[:8]}",
                                    "u")
    target = tmp_path / "tenders" / "at" / f"{uuid.uuid4().hex}.xml"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    values = dict(source="at_eforms", source_notice_id=record["source_notice_id"],
                  procedure_id=f"{MARK}-proc-corr", notice_type=record["notice_type"],
                  title=record["title"], buyer_name=record["buyer_name"],
                  buyer_country="AT", cpv_codes=record["cpv_codes"],
                  publication_date=record["publication_date"],
                  deadline=record["deadline"],
                  deadline_kind=record["deadline_kind"],
                  relevance_score=1.0, relevance_reasons="test", relevant=True,
                  raw_ref=f"tenders/at/{target.name}")
    values.update(overrides)
    notice = TenderNotice(**values)
    session.add(notice)
    session.flush()
    return notice


def test_corrigendum_extension_wins_over_the_original_deadline(session,
                                                               tmp_path):
    """Real pair: 415918-2025 (deadline 2025-07-29) and its corrigendum
    480470-2025 extending every lot to 2025-08-11 ('Fristerstreckung').
    The old min-over-notices rule kept 07-29 and read a still-open tender
    as 'Frist abgelaufen'. Newest publication decides."""
    from app.tenders.assess import harvest_notice_criteria

    original = _archived_notice(session, tmp_path,
                                "eforms_ted_415918_2025.xml")
    corrigendum = _archived_notice(session, tmp_path,
                                   "eforms_ted_480470_2025.xml")
    harvest_notice_criteria(session, original, profile={})
    harvest_notice_criteria(session, corrigendum, profile={})
    procedure = machine.procedure_for_notice(session, corrigendum, "worker:t")
    assert procedure.deadline.date().isoformat() == "2025-08-11"

    # and the order of harvesting must not matter
    harvest_notice_criteria(session, original, profile={})
    assert procedure.deadline.date().isoformat() == "2025-08-11"


def test_procedure_deadline_comes_from_the_eforms_archive_when_the_row_has_none(
        session, tmp_path):
    """DÖE carries no deadline in its CSV by design; the plan to take it
    from the archived eForms XML was never built, so every DÖE procedure
    read 'keine Frist bekannt'."""
    from app.tenders.assess import harvest_notice_criteria

    notice = _archived_notice(session, tmp_path, "eforms_ted_123005_2026.xml",
                              source="doee", deadline=None,
                              deadline_kind=None, raw_ref=None,
                              procedure_id=f"{MARK}-proc-doee")
    notice.eforms_ref = next(
        f"tenders/at/{p.name}" for p in (tmp_path / "tenders" / "at").iterdir())
    session.flush()
    harvest_notice_criteria(session, notice, profile={})
    procedure = machine.procedure_for_notice(session, notice, "worker:t")
    assert procedure.deadline is not None
    assert procedure.deadline_kind == "teilnahme"
    verdict_text = procedure.verdict_reasons or ""
    assert "Teilnahmeantragsfrist" in verdict_text
    assert notice.deadline is None            # the publication stays as-is


def test_verdict_excerpt_keeps_the_finding_whole():
    """The first missing item used to be cut at 120 characters — the demo
    reference read 'DN 300 unter gefordertem )' with the number gone. A
    long reason is now cut at its last clause boundary, else a word."""
    from app.tenders.gonogo import _excerpt
    reason = ("Referenz „Referenz Wasserverband Sonnleiten 2025: "
              "Absperrklappen DN100–DN300 — DEMO (fiktiv)“: "
              "DN 300 unter gefordertem 500 — nächste vorhandene "
              "Referenz, deckt die Anforderung nicht")
    cut = _excerpt(reason)
    assert cut.endswith("DN 300 unter gefordertem 500"), cut
    assert _excerpt("kurz") == "kurz"
    words = "Wort " * 60
    assert _excerpt(words).endswith("Wort …")
    assert len(_excerpt(words)) <= 162

