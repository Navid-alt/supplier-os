"""T6: X84 writer round-trip + pricing honesty, package assembly from
the Nachweis-Check, declaration templates, submission machine edges,
result-arrival proposal, draft rubric."""

import json
import pathlib
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from app.db import SessionLocal, engine
from app.models import (
    CriterionEvidence,
    EvidenceItem,
    TenderCriterion,
    TenderEvent,
    TenderNotice,
    TenderProcedure,
)
from app.tenders import procedure as machine
from app.tenders.x84 import PricedPosition, write_x84
from evals.tender_draft_eval import grade_draft_case

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "tenders"

try:
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

MARK = "t6test"


# ------------------------------------------------------ X84 (pure)

def _local(tag):
    return tag.rsplit("}", 1)[-1]

def test_x84_skeleton_prices_ctr_and_structure_echo():
    """Verified DA84 rules: reduced skeleton (no Qty/QU/Description —
    quantities are NEVER retransmitted), bidder in mandatory CTR>
    Address, UP with exactly 3 fraction digits, Totals per BoQCtgy,
    DP=84, structure keys (RNoPart path) echoed for the AVA rejoin."""
    from app.tenders.lv import parse_gaeb_xml
    x83 = (FIXTURES / "gaeb_x83_valves.xml").read_bytes()
    positions = parse_gaeb_xml(x83)
    assert positions
    rn = positions[0]["rn"]
    priced = [PricedPosition(rn=rn, article_no="AK-100",
                             unit_price=Decimal("100.50"),
                             line_total=Decimal("402.00"))]
    x84 = write_x84(x83, priced, {"name": "Testhandel GmbH",
                                  "street": "Teststr. 1",
                                  "pcode": "1010", "city": "Wien"})
    root = ET.fromstring(x84)
    assert "DA84" in root.tag
    assert next(n.text for n in root.iter()
                if _local(n.tag) == "DP") == "84"
    ups = [n.text for n in root.iter() if _local(n.tag) == "UP"]
    assert ups == ["100.500"]           # tgDecimal_13_3
    its = [n.text for n in root.iter() if _local(n.tag) == "IT"]
    assert its == ["402.00"]            # tgDecimal_13_2
    # bidder lives in CTR (OWN is the buyer's and does not exist in 84)
    assert not [n for n in root.iter() if _local(n.tag) == "OWN"]
    ctr = next(n for n in root.iter() if _local(n.tag) == "CTR")
    names = [c.text for a in ctr for c in a if _local(c.tag) == "Name1"]
    assert names == ["Testhandel GmbH"]
    # quantities are NOT retransmitted; the structure keys are
    assert not [n for n in root.iter() if _local(n.tag) == "Qty"]
    round_trip = parse_gaeb_xml(x84)
    assert [p["rn"] for p in round_trip] == [p["rn"] for p in positions]
    assert all(p["quantity"] is None for p in round_trip)
    # Totals on every category + the grand total
    ctgys = [n for n in root.iter() if _local(n.tag) == "BoQCtgy"]
    for ctgy in ctgys:
        assert [c for c in ctgy if _local(c.tag) == "Totals"], \
            "Totals is mandatory per BoQCtgy in the 84"
    assert next(n.text for n in root.iter()
                if _local(n.tag) == "Total") is not None
    # currency binds in AwardInfo
    award_info = next(n for n in root.iter()
                      if _local(n.tag) == "AwardInfo")
    assert next(c.text for c in award_info
                if _local(c.tag) == "Cur")


def test_x84_rejects_non_x83_and_unpriced_stay_unpriced():
    with pytest.raises(ValueError):
        write_x84(b"<GAEB xmlns='http://www.gaeb.de/GAEB_DA_XML/DA84/3.2'/>",
                  [], {})
    x83 = (FIXTURES / "gaeb_x83_valves.xml").read_bytes()
    x84 = write_x84(x83, [], {})       # nothing priced
    root = ET.fromstring(x84)
    assert not [n for n in root.iter() if _local(n.tag) == "UP"]


# ------------------------------------------------- draft rubric (pure)

def test_draft_rubric_catches_invented_numbers_and_prices():
    case = {"context": {"verfahren": "Lieferung von Absperrklappen für "
                        "das Wasserwerk", "auftraggeber": "Stadtwerke",
                        "firma": "V&P GmbH", "positionen": {"anzahl": 5},
                        "anlagen": ["Preisblatt"]}}
    good = {"betreff": "Angebot: Lieferung von Absperrklappen",
            "text": ("Sehr geehrte Damen und Herren, "
                     + "bezugnehmend auf das Verfahren Lieferung von "
                       "Absperrklappen für das Wasserwerk übersenden "
                       "wir unser Angebot. " * 6
                     + "Die Preise entnehmen Sie dem beigefügten "
                       "Preisblatt; die Anlagen liegen bei. "
                       "Mit freundlichen Grüßen V&P GmbH")}
    graded = grade_draft_case(good, case)
    assert graded["checks"]["keine_zahlen_erfunden"]
    assert graded["checks"]["preisblatt_verweis"]
    bad = {"betreff": "Angebot",
           "text": good["text"].replace(
               "unser Angebot.", "unser Angebot über 84.500 EUR mit "
               "Lieferung in 14 Tagen.", 1)}
    graded = grade_draft_case(bad, case)
    assert not graded["checks"]["keine_zahlen_erfunden"]
    assert not graded["checks"]["keine_preise"]
    assert "84.500" in graded["invented_numbers"] \
        or "14" in graded["invented_numbers"]


# ------------------------------------------------------ DB-backed

pytestmark_db = pytest.mark.skipif(not DB, reason="no database reachable")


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
        for model in (CriterionEvidence, TenderCriterion, TenderEvent):
            s.query(model).filter(
                model.procedure_id.in_(procedures)).delete(
                synchronize_session=False)
        s.query(TenderProcedure).filter(
            TenderProcedure.id.in_(procedures)).delete(
            synchronize_session=False)
    s.query(EvidenceItem).filter(
        EvidenceItem.title.like(f"{MARK}%")).delete(
        synchronize_session=False)
    s.query(TenderNotice).filter(
        TenderNotice.source_notice_id.like(f"{MARK}%")).delete(
        synchronize_session=False)
    s.commit()
    s.close()


def _bid_procedure(session):
    notice = TenderNotice(
        source="ted", source_notice_id=f"{MARK}-{uuid.uuid4().hex[:10]}",
        procedure_id=f"{MARK}-p-{uuid.uuid4().hex[:8]}",
        notice_type="competition", title="Lieferung Absperrklappen",
        buyer_name="Testwerke", buyer_country="DE", cpv_codes=[],
        relevance_score=1.0, relevance_reasons="test", relevant=True)
    session.add(notice)
    session.flush()
    procedure = machine.procedure_for_notice(session, notice, "worker:t")
    for status in (machine.P.SCREENED, machine.P.ASSESSED):
        machine.transition(session, procedure, status, "worker:t")
    machine.transition(session, procedure, machine.P.DECIDED_BID,
                       "reviewer@example.com")
    return notice, procedure


@pytestmark_db
def test_submission_arc_human_gates(session):
    _, procedure = _bid_procedure(session)
    machine.transition(session, procedure, machine.P.PACKAGE_DRAFT,
                       "worker:tender_package")
    with pytest.raises(machine.HumanRequired):
        machine.transition(session, procedure, machine.P.PACKAGE_READY,
                           "worker:tender_package")
    machine.transition(session, procedure, machine.P.PACKAGE_READY,
                       "reviewer@example.com")
    with pytest.raises(machine.HumanRequired):
        machine.transition(session, procedure, machine.P.SUBMITTED,
                           "worker:anything")
    machine.transition(session, procedure, machine.P.SUBMITTED,
                       "reviewer@example.com")
    assert procedure.status == "submitted"


@pytestmark_db
def test_package_assembly_manifest_gaps_and_templates(
        session, tmp_path, monkeypatch):
    import app.tenders.package as package_mod
    monkeypatch.setattr(package_mod, "PACKAGE_ROOT", tmp_path / "pkg")
    notice, procedure = _bid_procedure(session)
    run = uuid.uuid4()
    criteria = []
    for quote, family in (
            ("Eigenerklärung zum Nichtvorliegen von Ausschlussgründen "
             "nach §§ 123 und 124 GWB", "ausschluss"),
            ("Zertifikat nach DIN EN ISO 9001", "eignung-technisch"),
            ("Referenzen über vergleichbare Lieferungen",
             "eignung-technisch")):
        criterion = TenderCriterion(
            procedure_id=procedure.id, notice_id=notice.id,
            extraction_run=run, family=family, code=None,
            binds="bidder", verbatim_quote=quote, description=None,
            source_tier="structured", curable=None,
            extraction="deterministic")
        session.add(criterion)
        criteria.append(criterion)
    session.flush()
    cert_file = tmp_path / "iso.pdf"
    cert_file.write_bytes(b"%PDF-fake")
    item = EvidenceItem(kind="zertifikat", title=f"{MARK} ISO 9001",
                        attributes={"norm": "ISO 9001"},
                        file_path=str(cert_file))
    session.add(item)
    session.flush()
    match_run = uuid.uuid4()
    for criterion, status, evidence_id, reasons in (
            (criteria[0], "beschaffbar", None,
             "Eigenerklärung per Vorlage erstellbar"),
            (criteria[1], "gedeckt", item.id, "ISO 9001 (gültig)"),
            (criteria[2], "fehlt", None, "keine Referenz")):
        session.add(CriterionEvidence(
            procedure_id=procedure.id, criterion_id=criterion.id,
            evidence_id=evidence_id, match_run=match_run,
            status=status, reasons=reasons))
    session.flush()

    manifest = package_mod.assemble_package(session, procedure)
    files = "\n".join(manifest["files"])
    assert "iso.pdf" in files                       # gedeckt copied
    assert "123-124-gwb" in files                   # template filled
    assert any("fehlt: Referenzen" in g for g in manifest["gaps"])
    # unfilled placeholder (empty profile -> firma missing) is a GAP
    assert any("firma" in g for g in manifest["gaps"])
    assert manifest["zeitplan"]["status"] == "unbekannt"  # no deadline


@pytestmark_db
def test_result_arrival_records_proposal_event(session):
    notice, procedure = _bid_procedure(session)
    result_notice = TenderNotice(
        source="doee", source_notice_id=f"{MARK}-r-{uuid.uuid4().hex[:8]}",
        procedure_id=notice.procedure_id, notice_type="result",
        title=notice.title, buyer_name=notice.buyer_name,
        buyer_country="DE", cpv_codes=[], relevance_score=1.0,
        relevance_reasons="test", relevant=True)
    session.add(result_notice)
    session.flush()
    from app.tenders.poll import _flag_result_for_bid
    _flag_result_for_bid(session, result_notice)
    events = session.execute(select(TenderEvent).where(
        TenderEvent.procedure_id == procedure.id,
        TenderEvent.event == "result_arrived")).scalars().all()
    assert len(events) == 1
    assert "bestätigen" in events[0].detail["hint"]


# --------------------------------------- review-hardening pins (T6e)

def test_rubric_exact_match_after_normalization():
    """'26 Wochen' must NOT ride on context '2026'; German '5.000' in
    text vs 5000 in context is the SAME number; EUR-prefix prices are
    caught."""
    case = {"context": {"verfahren": "Lieferung Schieber im Jahr 2026",
                        "auftraggeber": "SW", "firma": "V&P",
                        "menge": 5000, "anlagen": []}}
    base = ("Sehr geehrte Damen und Herren, " + "wir bieten an. " * 12
            + "MEHR Mit freundlichen Grüßen V&P")
    ok = {"betreff": "Angebot: Lieferung Schieber",
          "text": base.replace("MEHR", "Wir liefern 5.000 Stück.")}
    graded = grade_draft_case(ok, case)
    assert graded["checks"]["keine_zahlen_erfunden"], graded
    bad = {"betreff": "Angebot: Lieferung Schieber",
           "text": base.replace("MEHR", "Lieferzeit 26 Wochen.")}
    graded = grade_draft_case(bad, case)
    assert not graded["checks"]["keine_zahlen_erfunden"]
    prefix_price = {"betreff": "Angebot: Lieferung Schieber",
                    "text": base.replace("MEHR", "Gesamt EUR 5.000.")}
    graded = grade_draft_case(prefix_price, case)
    assert not graded["checks"]["keine_preise"]
    invented_subject = {"betreff": "Angebot Nr. 4711",
                        "text": base.replace("MEHR", "")}
    graded = grade_draft_case(invented_subject, case)
    assert not graded["checks"]["keine_zahlen_erfunden"]


def test_x84_menge_offen_carries_up_without_it():
    from app.tenders.lv import parse_gaeb_xml
    x83 = (FIXTURES / "gaeb_x83_valves.xml").read_bytes()
    positions = parse_gaeb_xml(x83)
    rn = positions[0]["rn"]
    priced = [PricedPosition(rn=rn, article_no="AK-100",
                             unit_price=Decimal("100.50"),
                             line_total=None,
                             note="Menge offen — nur Einheitspreis")]
    x84 = write_x84(x83, priced, {"name": "T", "street": "S",
                                  "pcode": "1", "city": "W"})
    root = ET.fromstring(x84)
    assert [n.text for n in root.iter() if _local(n.tag) == "UP"] == \
        ["100.500"]
    assert not [n for n in root.iter() if _local(n.tag) == "IT"]
    totals = [n.text for n in root.iter() if _local(n.tag) == "Total"]
    assert all(t == "0.00" for t in totals)   # no invented totals


def test_template_tokens_do_not_fire_on_bare_numbers():
    from app.tenders.package import _template_for
    assert _template_for("Referenzliste mit mindestens 123 Positionen "
                         "der letzten Jahre") is None
    assert _template_for("Eigenerklärung zum Nichtvorliegen von "
                         "Ausschlussgründen nach §§ 123, 124 GWB"
                         .lower()) is not None
    assert _template_for("erklärung zu § 19 abs. 3 milog") is not None


def test_schedule_expired_deadline_is_abgelaufen():
    from types import SimpleNamespace

    from app.tenders.package import submission_schedule
    procedure = SimpleNamespace(deadline=datetime(
        2026, 1, 1, tzinfo=timezone.utc))
    schedule = submission_schedule(
        procedure, {"todos": []}, {},
        now=datetime(2026, 8, 1, tzinfo=timezone.utc))
    assert schedule["status"] == "abgelaufen"


@pytestmark_db
def test_bidder_address_gaps_reach_the_manifest(
        session, tmp_path, monkeypatch):
    import app.tenders.package as package_mod
    monkeypatch.setattr(package_mod, "PACKAGE_ROOT", tmp_path / "pkg")
    _, procedure = _bid_procedure(session)
    manifest = package_mod.assemble_package(session, procedure)
    address_gaps = [g for g in manifest["gaps"]
                    if "Bieteradresse" in g]
    assert len(address_gaps) == 4      # empty profile: all four missing
    assert any("Street" in g for g in address_gaps)


@pytestmark_db
def test_result_hook_twin_resolution_and_idempotency(session):
    notice, procedure = _bid_procedure(session)
    twin_result = TenderNotice(
        source="doee",
        source_notice_id=f"{MARK}-tw-{uuid.uuid4().hex[:8]}",
        procedure_id=f"{MARK}-OTHER-{uuid.uuid4().hex[:6]}",
        notice_type="result", title=notice.title,
        buyer_name=notice.buyer_name, buyer_country="DE",
        cpv_codes=[], relevance_score=1.0, relevance_reasons="t",
        relevant=True, cross_source_duplicate_of=notice.id)
    session.add(twin_result)
    session.flush()
    from app.tenders.poll import _flag_result_for_bid
    _flag_result_for_bid(session, twin_result)
    _flag_result_for_bid(session, twin_result)   # idempotent
    events = session.execute(select(TenderEvent).where(
        TenderEvent.procedure_id == procedure.id,
        TenderEvent.event == "result_arrived")).scalars().all()
    assert len(events) == 1            # twin resolved, exactly once


def test_deactivated_rule_version_never_resurrects_its_predecessor():
    """price_line picks the newest version per identity and only THEN
    honours `active`. x84 pre-filtered active in SQL, so a deactivated
    v2 was invisible to that selection and its superseded v1 came back
    to life, discounting the bid at the old rate."""
    from decimal import Decimal
    from types import SimpleNamespace

    from app.pricing import price_line

    def rule(version, pct, active):
        return SimpleNamespace(
            rule_type="customer_discount", name="Aktion", customer_id=None,
            version=version, active=active, valid_from=None, valid_to=None,
            params={"discount_pct": pct})

    product = SimpleNamespace(list_price=Decimal("100.00"),
                              cost_price=Decimal("40.00"))
    v1, v2 = rule(1, 12, True), rule(2, 0, False)

    # both versions present (what x84 now loads): v2 wins, is inactive,
    # so NO discount survives
    line = price_line(product, 1, [v1, v2], customer_id=None)
    assert line.discount_pct == 0

    # the old pre-filtered list would have applied v1's 12%
    stale = price_line(product, 1, [v1], customer_id=None)
    assert stale.discount_pct == 12


def test_price_table_pairs_rows_by_position_not_by_number(tmp_path):
    """Position numbers repeat across Lose and across LV documents; a
    dict keyed on rn kept the last one and printed another position's
    price on the row."""
    from decimal import Decimal
    from types import SimpleNamespace

    from openpyxl import load_workbook

    from app.tenders.x84 import PricedPosition, price_table_xlsx

    positions = [
        SimpleNamespace(rn="1.10", quantity=Decimal("2"), unit="Stk",
                        short_text="Klappe A"),
        SimpleNamespace(rn="1.10", quantity=Decimal("5"), unit="Stk",
                        short_text="Klappe B"),
    ]
    priced = [
        PricedPosition(rn="1.10", article_no="A-1",
                       unit_price=Decimal("10.00"),
                       line_total=Decimal("20.00")),
        PricedPosition(rn="1.10", article_no="B-2",
                       unit_price=Decimal("30.00"),
                       line_total=Decimal("150.00")),
    ]
    out = tmp_path / "preisblatt.xlsx"
    price_table_xlsx(priced, positions, str(out))

    rows = list(load_workbook(out).active.iter_rows(values_only=True))[1:]
    assert [r[4] for r in rows] == ["A-1", "B-2"]
    assert [r[6] for r in rows] == [Decimal("20.00"), Decimal("150.00")]


def test_price_alarm_todo_never_carries_the_cost_price():
    """The to-do lands in the package manifest and checklist PDF —
    files sitting in the folder the operator uploads from. Dumping the
    raw alert dict put our purchase price and margin in there."""
    import pathlib as _pathlib

    source = (_pathlib.Path(__file__).resolve().parent.parent
              / "scripts" / "tender_package.py").read_text(encoding="utf-8")
    assert "{alert}" not in source
    assert "Preis vor Abgabe" in source

    # the guard still produces the figures internally, for applied_rules
    from decimal import Decimal
    from types import SimpleNamespace

    from app.pricing import evaluate_guards

    product = SimpleNamespace(cost_price=Decimal("40.00"))
    alerts = evaluate_guards(Decimal("41.00"), Decimal("0"), product)
    assert alerts and alerts[0]["kind"] == "margin_floor"
    assert "cost" in alerts[0]


def test_zeitvertrag_83z_is_refused_not_misstated():
    """83Z: the buyer PRESETS the unit prices and the bidder answers with
    a Zu-/Abschlag. Catalog UPs under a DA84Z/DP-84 skeleton matched
    neither schema AND misstated the offer."""
    import pathlib as _pathlib

    from app.tenders.x84 import write_x84

    source = (_pathlib.Path(__file__).parent / "fixtures" / "tenders"
              / "gaeb_x83z_official.xml").read_bytes()
    with pytest.raises(ValueError, match="Zeitvertrag"):
        write_x84(source, [], {"name": "Test GmbH"})


def _matched_procedure(session, tmp_path):
    """A decided procedure with one match run (so assembly goes past
    the no-match-run early return)."""
    notice, procedure = _bid_procedure(session)
    criterion = TenderCriterion(
        procedure_id=procedure.id, notice_id=notice.id,
        extraction_run=uuid.uuid4(), family="formal", code=None,
        binds="bidder", verbatim_quote="Angebot in deutscher Sprache",
        description=None, source_tier="structured", curable=None,
        extraction="deterministic")
    session.add(criterion)
    session.flush()
    session.add(CriterionEvidence(
        procedure_id=procedure.id, criterion_id=criterion.id,
        evidence_id=None, match_run=uuid.uuid4(), status="unklar",
        reasons="menschlich"))
    session.flush()
    return procedure


@pytestmark_db
def test_every_lv_document_gets_its_own_named_x84(session, tmp_path,
                                                  monkeypatch):
    """One fixed 'Angebot.x84' meant each --document pass erased the
    previous X84 (the folder is rebuilt every pass), and an unnamed file
    invited uploading Los B's X84 for Los A."""
    import app.tenders.package as package_mod
    monkeypatch.setattr(package_mod, "PACKAGE_ROOT", tmp_path / "pkg")
    procedure = _matched_procedure(session, tmp_path)

    manifest = package_mod.assemble_package(
        session, procedure,
        x84_payloads={"aaaaaaaa-1111": b"<A/>", "bbbbbbbb-2222": b"<B/>"})
    folder = tmp_path / "pkg" / str(procedure.id) / "30_Preisblatt"
    assert sorted(p.name for p in folder.iterdir()) == [
        "Angebot_aaaaaaaa.x84", "Angebot_bbbbbbbb.x84"]
    assert (folder / "Angebot_bbbbbbbb.x84").read_bytes() == b"<B/>"
    # the cover letter gets a document LABEL, once — never our paths
    assert manifest["anlagen"] == ["Preisblatt"]


@pytestmark_db
def test_crashed_assembly_leaves_no_stale_manifest(session, tmp_path,
                                                   monkeypatch):
    """If assembly dies half-way, the API's ready gate must not find the
    PREVIOUS zero-gap manifest sitting over a half-wiped folder."""
    import app.tenders.package as package_mod
    monkeypatch.setattr(package_mod, "PACKAGE_ROOT", tmp_path / "pkg")
    procedure = _matched_procedure(session, tmp_path)
    package_mod.assemble_package(session, procedure)
    manifest_path = tmp_path / "pkg" / str(procedure.id) / "00_MANIFEST.json"
    assert manifest_path.exists()

    def boom(*a, **k):
        raise RuntimeError("disk full")

    monkeypatch.setattr(package_mod, "submission_schedule", boom)
    with pytest.raises(RuntimeError):
        package_mod.assemble_package(session, procedure)
    assert not manifest_path.exists()


# ------------------------------------- ready gate vs a stale manifest

REVIEWER = "chef@example.com"
ISO_QUOTE = "Zertifikat nach DIN EN ISO 9001"


def _addressed_profile(tmp_path, monkeypatch):
    """A bidder address on file, so the only possible gaps are the
    Nachweise (the empty-profile default would gap every package)."""
    import app.tenders.profile as profile_mod
    path = tmp_path / "company_profile.json"
    path.write_text(json.dumps({
        "company_name": "Testhandel GmbH", "street": "Teststraße 1",
        "pcode": "1010", "city": "Wien", "country": "AT",
        "qes_available": True}), encoding="utf-8")
    monkeypatch.setattr(profile_mod, "PROFILE_PATH", path)


def _iso_bid(session, tmp_path, deadline, valid_until):
    """A decided bid with one ISO 9001 demand, a certificate file on
    disk, deadline columns settled and the package in draft."""
    from app.tenders.assess import refresh_procedure
    notice = TenderNotice(
        source="ted", source_notice_id=f"{MARK}-{uuid.uuid4().hex[:10]}",
        procedure_id=f"{MARK}-p-{uuid.uuid4().hex[:8]}",
        notice_type="competition", title="Lieferung Absperrklappen",
        buyer_name="Testwerke", buyer_country="DE", cpv_codes=[],
        relevance_score=1.0, relevance_reasons="test", relevant=True,
        publication_date=deadline - timedelta(days=30),
        deadline=deadline, deadline_kind="angebot")
    session.add(notice)
    session.flush()
    procedure = machine.procedure_for_notice(session, notice, "worker:t")
    session.add(TenderCriterion(
        procedure_id=procedure.id, notice_id=notice.id,
        extraction_run=uuid.uuid4(), family="eignung-technisch",
        code="slc-abil-mgmt-qual", binds="bidder", verbatim_quote=ISO_QUOTE,
        description=None, source_tier="structured", curable=None,
        extraction="deterministic"))
    cert = tmp_path / "iso9001.pdf"
    cert.write_bytes(b"%PDF-fake")
    session.add(EvidenceItem(
        kind="zertifikat", title=f"{MARK} ISO 9001",
        attributes={"norm": "ISO 9001"}, valid_until=valid_until,
        file_path=str(cert)))
    session.flush()
    for status in (machine.P.SCREENED, machine.P.ASSESSED):
        machine.transition(session, procedure, status, "worker:t")
    machine.transition(session, procedure, machine.P.DECIDED_BID, REVIEWER)
    machine.transition(session, procedure, machine.P.PACKAGE_DRAFT,
                       "worker:tender_package")
    refresh_procedure(session, procedure, {},
                      now=deadline - timedelta(days=10))
    session.flush()
    return notice, procedure


def _decide_ready(session, procedure):
    from fastapi import HTTPException

    from app.main import tender_decide
    from app.schemas import TenderDecisionRequest
    try:
        return tender_decide(procedure.id,
                             TenderDecisionRequest(decision="ready"),
                             session=session, reviewer=REVIEWER)
    except HTTPException as exc:
        return exc


@pytestmark_db
def test_withdrawn_sign_off_is_not_re_granted_over_the_stale_folder(
        session, tmp_path, monkeypatch):
    """Reproduced: sign-off under run R1 (ISO gedeckt, file copied, zero
    gaps); a Fristerstreckung moved the deadline past the certificate's
    expiry; the daily run wrote R2 (beschaffbar, 'Erneuerung nötig') and
    withdrew the sign-off — and 'Paket freigeben' re-granted it at once,
    because the gate only read the gaps of the manifest still on disk
    from R1, whose folder holds the certificate that expires first."""
    import app.tenders.package as package_mod
    from app.tenders.assess import refresh_procedure
    from app.tenders.evidence import match_procedure
    monkeypatch.setattr(package_mod, "PACKAGE_ROOT", tmp_path / "pkg")
    _addressed_profile(tmp_path, monkeypatch)
    now = datetime.now(timezone.utc)
    d1 = now + timedelta(days=10)
    notice, procedure = _iso_bid(session, tmp_path, d1,
                                 valid_until=d1 + timedelta(days=10))
    assert match_procedure(session, procedure, {}, now=now).gedeckt == 1
    manifest = package_mod.assemble_package(session, procedure)
    assert manifest["gaps"] == [] and manifest["match_run"]
    assert manifest["deadline_latest"] is not None
    assert _decide_ready(session, procedure)["status"] == "package_ready"

    notice.deadline = d1 + timedelta(days=20)          # Fristerstreckung
    session.flush()
    refresh_procedure(session, procedure, {}, now=now)
    session.flush()
    assert procedure.status == "package_draft"         # withdrawn

    refused = _decide_ready(session, procedure)
    assert refused.status_code == 409
    assert "veraltet" in refused.detail["error"]
    assert any("Nachweis-Abgleich" in g for g in refused.detail["gaps"])
    assert any("Frist seit der Zusammenstellung" in g
               for g in refused.detail["gaps"])
    session.refresh(procedure)
    assert procedure.status == "package_draft"

    # re-assembled under the current run: the expiring certificate is
    # out of the folder, the renewal is named — THAT set can be signed
    manifest = package_mod.assemble_package(session, procedure)
    assert not [f for f in manifest["files"] if "iso9001" in f]
    assert any("Erneuerung nötig" in t for t in manifest["todos"])
    assert _decide_ready(session, procedure)["status"] == "package_ready"


@pytestmark_db
def test_ready_gate_refuses_criteria_newer_than_the_match_run(
        session, tmp_path, monkeypatch):
    """Criteria that arrive after the latest Nachweis-Abgleich (a
    document or LLM split) are in neither the run nor the folder: the
    gate refuses, and assembly over that run records it as a gap. A
    manifest from before the basis check (no basis keys) is stale too."""
    import app.tenders.package as package_mod
    from app.tenders.evidence import match_procedure
    monkeypatch.setattr(package_mod, "PACKAGE_ROOT", tmp_path / "pkg")
    _addressed_profile(tmp_path, monkeypatch)
    now = datetime.now(timezone.utc)
    d1 = now + timedelta(days=10)
    notice, procedure = _iso_bid(session, tmp_path, d1,
                                 valid_until=d1 + timedelta(days=400))
    match_procedure(session, procedure, {}, now=now)
    assert package_mod.assemble_package(session, procedure)["gaps"] == []
    manifest_path = tmp_path / "pkg" / str(procedure.id) / \
        "00_MANIFEST.json"

    legacy = json.loads(manifest_path.read_text(encoding="utf-8"))
    del legacy["deadline_latest"]
    manifest_path.write_text(json.dumps(legacy), encoding="utf-8")
    assert package_mod.ready_refusal(session, procedure) is not None
    package_mod.assemble_package(session, procedure)
    assert package_mod.ready_refusal(session, procedure) is None

    session.add(TenderCriterion(
        procedure_id=procedure.id, notice_id=notice.id,
        extraction_run=uuid.uuid4(), family="eignung-technisch",
        code=None, binds="bidder",
        verbatim_quote="Referenzliste über vergleichbare Lieferungen",
        description=None, source_tier="notice-prose", curable=None,
        extraction="llm"))
    session.flush()
    refused = _decide_ready(session, procedure)
    assert refused.status_code == 409
    assert any("neue Kriterien" in g for g in refused.detail["gaps"])
    manifest = package_mod.assemble_package(session, procedure)
    assert any("älter als die aktuellen Kriterien" in g
               for g in manifest["gaps"])
