"""E4/E5: the verified Austrian law facts (VergRG-2026 branch keyed on
the procedure's Einleitung, Direktvergabe thresholds) and the
jurisdiction guard that keeps German-law declaration templates out of
Austrian packages."""

import uuid
from datetime import date, datetime, timezone

import pytest
from sqlalchemy import select, text

from app.db import SessionLocal, engine
from app.models import (
    CriterionEvidence,
    TenderCriterion,
    TenderEvent,
    TenderNotice,
    TenderProcedure,
)
from app.tenders import procedure as machine
from app.tenders.rechtslage import (
    at_rechtslage,
    direktvergabe_schwelle_liefer,
    procedure_published,
    rechtslage_for,
)

MARK = "e4test"

try:
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

db = pytest.mark.skipif(not DB, reason="no database reachable")


# ------------------------------------------------------------- pure

def test_direktvergabe_thresholds_are_the_verified_ones():
    # procedures initiated under the Schwellenwerteverordnung 2025
    assert direktvergabe_schwelle_liefer(date(2026, 2, 28), False)[0] == \
        143_000
    assert direktvergabe_schwelle_liefer(date(2025, 7, 22), True)[0] == \
        143_000
    # from the Vergaberechtsgesetz 2026 on: § 12 Abs. 1 Z 1 amount /
    # § 213 Abs. 2 Z 2
    public, source = direktvergabe_schwelle_liefer(date(2026, 3, 1), False)
    assert public == 140_000 and "214/2026" in source
    assert direktvergabe_schwelle_liefer(date(2026, 9, 25), True)[0] == \
        150_000
    # never extrapolated backwards past what was verified
    assert direktvergabe_schwelle_liefer(date(2025, 7, 21), False) is None


def test_vergrg_branch_keys_on_the_einleitung_proxy():
    assert at_rechtslage(date(2026, 2, 27))["regime"] == "alt"
    assert at_rechtslage(date(2026, 3, 5))["regime"] == "unklar"
    new = at_rechtslage(date(2026, 4, 1))
    assert new["regime"] == "neu" and "§ 79 Abs. 2" in new["text"]
    assert at_rechtslage(None)["regime"] == "unbekannt"


# ------------------------------------------------------------- DB

@pytest.fixture()
def session():
    s = SessionLocal()
    yield s
    s.rollback()
    procedures = s.execute(select(TenderProcedure.id).where(
        TenderProcedure.procedure_key.like(f"{MARK}%"))).scalars().all()
    if procedures:
        for model in (CriterionEvidence, TenderCriterion, TenderEvent):
            s.query(model).filter(model.procedure_id.in_(procedures)) \
                .delete(synchronize_session=False)
        s.query(TenderProcedure).filter(
            TenderProcedure.id.in_(procedures)).delete(
            synchronize_session=False)
    s.query(TenderNotice).filter(
        TenderNotice.source_notice_id.like(f"{MARK}%")).delete(
        synchronize_session=False)
    s.commit()
    s.close()


def _notice(procedure_key, notice_type, published, country="AT"):
    return TenderNotice(
        source="ted", source_notice_id=f"{MARK}-{uuid.uuid4().hex[:10]}",
        procedure_id=procedure_key, notice_type=notice_type,
        title="Lieferung Schieber", buyer_name="Wasserverband",
        buyer_country=country, cpv_codes=[], relevance_score=1.0,
        relevance_reasons="test", relevant=True,
        publication_date=published)


@db
def test_einleitung_proxy_is_the_earliest_competition_notice(session):
    key = f"{MARK}-p-{uuid.uuid4().hex[:8]}"
    competition = _notice(key, "competition",
                          datetime(2026, 4, 2, 9, tzinfo=timezone.utc))
    session.add(competition)
    session.flush()
    procedure = machine.procedure_for_notice(session, competition,
                                             "worker:t")
    # a PIN before and a later corrigendum-style competition republish
    session.add_all([
        _notice(key, "planning", datetime(2026, 1, 5, tzinfo=timezone.utc)),
        _notice(key, "competition",
                datetime(2026, 5, 1, tzinfo=timezone.utc)),
        _notice(key, "result", datetime(2026, 1, 1, tzinfo=timezone.utc)),
    ])
    session.flush()
    assert procedure_published(session, procedure) == date(2026, 4, 2)
    assert rechtslage_for(session, procedure)["regime"] == "neu"
    procedure.buyer_country = "DE"
    assert rechtslage_for(session, procedure) is None


@db
def test_nachweis_check_carries_the_rechtslage_for_at(session):
    from app.tenders.evidence import match_procedure
    from app.tenders.missing import missing_proof, report_lines
    key = f"{MARK}-p-{uuid.uuid4().hex[:8]}"
    notice = _notice(key, "competition",
                     datetime(2026, 2, 10, tzinfo=timezone.utc))
    session.add(notice)
    session.flush()
    procedure = machine.procedure_for_notice(session, notice, "worker:t")
    session.add(TenderCriterion(
        procedure_id=procedure.id, notice_id=notice.id,
        extraction_run=uuid.uuid4(), family="eignung-technisch",
        code=None, binds="bidder",
        verbatim_quote="Zertifikat nach DIN EN ISO 9001",
        description=None, source_tier="structured", curable=None,
        extraction="deterministic"))
    session.flush()
    match_procedure(session, procedure, {})
    report = missing_proof(session, procedure)
    assert report["rechtslage"]["regime"] == "alt"
    assert any(line.startswith("Rechtslage: BVergG 2018")
               for line in report_lines(report))


# ------------------------------------------------------------- E5 guard

@db
def test_german_law_templates_never_fill_an_austrian_package(
        session, tmp_path, monkeypatch):
    import app.tenders.package as package_mod
    monkeypatch.setattr(package_mod, "PACKAGE_ROOT", tmp_path)
    key = f"{MARK}-p-{uuid.uuid4().hex[:8]}"
    notice = _notice(key, "competition",
                     datetime(2026, 4, 2, tzinfo=timezone.utc))
    session.add(notice)
    session.flush()
    procedure = machine.procedure_for_notice(session, notice, "worker:t")
    run, match_run = uuid.uuid4(), uuid.uuid4()
    for quote in ("Erklärung über das Nichtvorliegen von "
                  "Ausschlussgründen",
                  "Eigenerklärung zur Verordnung (EU) Nr. 833/2014"):
        criterion = TenderCriterion(
            procedure_id=procedure.id, notice_id=notice.id,
            extraction_run=run, family="ausschluss", code=None,
            binds="bidder", verbatim_quote=quote, description=None,
            source_tier="structured", curable=None,
            extraction="deterministic")
        session.add(criterion)
        session.flush()
        session.add(CriterionEvidence(
            procedure_id=procedure.id, criterion_id=criterion.id,
            evidence_id=None, match_run=match_run, status="beschaffbar",
            reasons="Eigenerklärung — Standardformular"))
    session.flush()
    manifest = package_mod.assemble_package(session, procedure)
    files = "\n".join(manifest["files"])
    assert "123-124-gwb" not in files          # GWB is German law
    assert "russland-833-2014" in files        # EU law applies in AT
    assert any("§ 78 BVergG" in todo for todo in manifest["todos"])
