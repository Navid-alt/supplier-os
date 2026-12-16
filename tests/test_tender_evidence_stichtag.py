"""E1 Stichtag: evidence must hold AT THE DEADLINE, not only today —
the zero-false-gedeckt battery extended to time (a certificate valid
today but expired by the Angebotsfrist, an extract fresh today but stale
by then). Plus the DGRL product-demand rule (E4b): 'CE nach DGRL' on
water valves <= DN 200 is a flagged likely over-ask, never fehlt and
never gedeckt."""

import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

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
from app.tenders.evidence import (
    demands_dgrl,
    match_criterion,
    match_procedure,
    stichtag_for,
)

NOW = datetime(2026, 9, 1, 10, 0, tzinfo=timezone.utc)
DEADLINE = NOW + timedelta(days=40)          # 2026-10-11
MARK = "e1test"

try:
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

db = pytest.mark.skipif(not DB, reason="no database reachable")


def _criterion(quote, code=None, family="eignung-technisch",
               binds="bidder"):
    return SimpleNamespace(
        code=code, verbatim_quote=quote, description=None, binds=binds,
        family=family, source_tier="structured", extraction="llm",
        created_at=NOW, id=uuid.uuid4())


def _item(kind, title, attrs=None, valid_until=None, issued_at=None,
          valid_from=None, issuer=None):
    return EvidenceItem(
        id=uuid.uuid4(), kind=kind, title=title, issuer=issuer,
        attributes=attrs or {}, valid_until=valid_until,
        issued_at=issued_at, valid_from=valid_from)


ISO = "Zertifikat nach DIN EN ISO 9001"


# ------------------------------------------------ validity at deadline

def test_cert_expiring_before_deadline_is_never_gedeckt():
    item = _item("zertifikat", "ISO 9001 TÜV", {"norm": "ISO 9001"},
                 valid_until=DEADLINE - timedelta(days=5))
    match = match_criterion(_criterion(ISO, "slc-abil-mgmt-qual"),
                            [item], {}, NOW, deadline=DEADLINE,
                            deadline_kind="angebot")
    assert match.status == "beschaffbar"
    assert "Angebotsfrist" in match.reasons
    assert "Erneuerung nötig" in match.reasons
    assert match.evidence_id == item.id
    # the SAME cert without a deadline is gedeckt today — and says the
    # deadline was never checked
    today = match_criterion(_criterion(ISO, "slc-abil-mgmt-qual"),
                            [item], {}, NOW)
    assert today.status == "gedeckt"
    assert "unbekannt" in today.reasons


def test_cert_valid_past_deadline_is_gedeckt_and_names_the_stichtag():
    item = _item("zertifikat", "ISO 9001 TÜV", {"norm": "ISO 9001"},
                 valid_until=DEADLINE + timedelta(days=1))
    match = match_criterion(_criterion(ISO, "slc-abil-mgmt-qual"),
                            [item], {}, NOW, deadline=DEADLINE,
                            deadline_kind="angebot")
    assert match.status == "gedeckt"
    assert "geprüft zur Angebotsfrist 2026-10-11" in match.reasons


def test_two_stage_procedure_checks_at_the_teilnahmeantragsfrist():
    item = _item("zertifikat", "ISO 9001", {"norm": "ISO 9001"},
                 valid_until=DEADLINE - timedelta(days=1))
    match = match_criterion(_criterion(ISO, "slc-abil-mgmt-qual"),
                            [item], {}, NOW, deadline=DEADLINE,
                            deadline_kind="teilnahme")
    assert match.status == "beschaffbar"
    assert "Teilnahmeantragsfrist" in match.reasons


def test_fresh_today_but_stale_at_deadline_must_be_re_requested():
    """'nicht älter als drei Monate' (90 days): issued 70 days ago is
    fresh today, 110 days old at the deadline."""
    item = _item("registrierung", "Handelsregisterauszug",
                 issued_at=NOW - timedelta(days=70))
    criterion = _criterion(
        "Handelsregisterauszug, nicht älter als drei Monate",
        "slc-suit-reg-trade", "eignung-befugt")
    match = match_criterion(criterion, [item], {}, NOW,
                            deadline=DEADLINE, deadline_kind="angebot")
    assert match.status == "beschaffbar"
    assert "vor Abgabe neu anfordern" in match.reasons
    # fresh enough at the deadline -> gedeckt
    fresh = _item("registrierung", "Handelsregisterauszug neu",
                  issued_at=NOW - timedelta(days=10))
    assert match_criterion(criterion, [fresh], {}, NOW, deadline=DEADLINE,
                           deadline_kind="angebot").status == "gedeckt"


def test_stale_today_stays_fehlt():
    """The pre-E1 semantics hold: already too old today is fehlt."""
    item = _item("registrierung", "Handelsregisterauszug",
                 issued_at=NOW - timedelta(days=200))
    match = match_criterion(
        _criterion("Handelsregisterauszug, nicht älter als drei Monate",
                   "slc-suit-reg-trade", "eignung-befugt"),
        [item], {}, NOW, deadline=DEADLINE, deadline_kind="angebot")
    assert match.status == "fehlt"


def test_insurance_expiring_before_deadline_is_never_gedeckt():
    item = _item("versicherung", "Betriebshaftpflicht",
                 {"deckung_eur": 5_000_000},
                 valid_until=DEADLINE - timedelta(days=3))
    match = match_criterion(
        _criterion("Betriebshaftpflichtversicherung mit mindestens "
                   "3 Mio. EUR Deckungssumme", "slc-stand-ins",
                   "eignung-wirtschaftlich"),
        [item], {}, NOW, deadline=DEADLINE, deadline_kind="angebot")
    assert match.status == "beschaffbar"
    assert "Deckung" in match.reasons and "Erneuerung" in match.reasons


def test_manufacturer_cert_expiring_before_deadline_is_never_gedeckt():
    item = _item("hersteller-zertifikat", "DVGW Klappe",
                 {"cert": "DVGW", "manufacturer": "ari"},
                 valid_until=DEADLINE - timedelta(days=2), issuer="ARI")
    match = match_criterion(
        _criterion("Armaturen mit DVGW-Zulassung", None, "produkt",
                   "product"),
        [item], {}, NOW, deadline=DEADLINE, deadline_kind="angebot")
    assert match.status == "beschaffbar"
    assert "beim Hersteller anfordern" in match.reasons


def test_reference_leaving_the_window_by_the_deadline_is_unklar():
    """A reference cannot be renewed; whether 'letzte drei Jahre' counts
    back from the deadline is the tender's wording — a human call."""
    ref = _item("referenz", "Klappen Stadtwerke",
                {"families": ["absperrklappe"], "dn_max": 400,
                 "pn": [16]},
                issued_at=NOW - timedelta(days=3 * 365 - 10))
    match = match_criterion(
        _criterion("Referenzen aus den letzten drei Jahren über die "
                   "Lieferung von Absperrklappen DN ≥ 300",
                   "slc-abil-ref-supply"),
        [ref], {}, NOW, deadline=DEADLINE, deadline_kind="angebot")
    assert match.status == "unklar"
    assert "Stichtag des Referenzzeitraums" in match.reasons


def test_a_row_valid_at_the_deadline_beats_a_renewal_candidate():
    expiring = _item("zertifikat", "ISO 9001 alt", {"norm": "ISO 9001"},
                     valid_until=DEADLINE - timedelta(days=1))
    good = _item("zertifikat", "ISO 9001 neu", {"norm": "ISO 9001"},
                 valid_until=DEADLINE + timedelta(days=700))
    match = match_criterion(_criterion(ISO, "slc-abil-mgmt-qual"),
                            [expiring, good], {}, NOW, deadline=DEADLINE,
                            deadline_kind="angebot")
    assert match.status == "gedeckt"
    assert match.evidence_id == good.id


def test_renewal_outranks_unklar_but_wrong_subject_never_renews():
    # an ISO 9001 row expiring before the deadline says nothing about an
    # ISO 14001 demand — no 'Erneuerung' advice for the wrong norm
    wrong = _item("zertifikat", "ISO 9001", {"norm": "ISO 9001"},
                  valid_until=DEADLINE - timedelta(days=1))
    match = match_criterion(
        _criterion("Umweltmanagement nach DIN EN ISO 14001",
                   "slc-abil-mgmt-env"),
        [wrong], {}, NOW, deadline=DEADLINE, deadline_kind="angebot")
    assert match.status == "unklar"
    assert "Erneuerung" not in match.reasons


def test_passed_deadline_is_checked_at_the_deadline_and_says_so():
    """Once the deadline has passed the bid went in THEN (§ 79 Abs. 1
    BVergG 2018 Stichtag): a certificate valid at the deadline and
    expired since still backed it. Re-checking at 'today' made it
    'fehlt' and withdrew the package sign-off the day after."""
    passed = NOW - timedelta(days=2)
    item = _item("zertifikat", "ISO 9001", {"norm": "ISO 9001"},
                 valid_until=NOW + timedelta(days=30))
    match = match_criterion(_criterion(ISO, "slc-abil-mgmt-qual"),
                            [item], {}, NOW, deadline=passed,
                            deadline_kind="angebot")
    assert match.status == "gedeckt"
    assert "abgelaufen" in match.reasons and "Abgleich" in match.reasons
    assert "Gültigkeit zu dieser Frist geprüft" in match.reasons

    ran_out_since = _item("zertifikat", "ISO 9001", {"norm": "ISO 9001"},
                          valid_until=passed + timedelta(hours=18))
    match = match_criterion(_criterion(ISO, "slc-abil-mgmt-qual"),
                            [ran_out_since], {}, NOW, deadline=passed,
                            deadline_kind="angebot")
    assert match.status == "gedeckt", match.reasons

    # zero-false-gedeckt still holds AT the deadline: expired before it,
    # or valid only from after it, never backed the bid
    before = _item("zertifikat", "ISO 9001", {"norm": "ISO 9001"},
                   valid_until=passed - timedelta(days=1))
    match = match_criterion(_criterion(ISO, "slc-abil-mgmt-qual"),
                            [before], {}, NOW, deadline=passed,
                            deadline_kind="angebot")
    assert match.status == "fehlt"
    assert "zur Angebotsfrist" in match.reasons
    after = _item("zertifikat", "ISO 9001", {"norm": "ISO 9001"},
                  valid_from=passed + timedelta(days=1),
                  valid_until=NOW + timedelta(days=300))
    assert match_criterion(_criterion(ISO, "slc-abil-mgmt-qual"), [after],
                           {}, NOW, deadline=passed,
                           deadline_kind="angebot").status == "fehlt"
    # freshness is judged at the deadline too: 89 days old then (fresh),
    # 91 today — it went in fresh; 100 days old then never was
    demand = _criterion("Handelsregisterauszug, nicht älter als drei "
                        "Monate", "slc-suit-reg-trade", "eignung-befugt")
    fresh_then = _item("registrierung", "Handelsregisterauszug",
                       issued_at=passed - timedelta(days=89))
    assert match_criterion(demand, [fresh_then], {}, NOW, deadline=passed,
                           deadline_kind="angebot").status == "gedeckt"
    stale_then = _item("registrierung", "Handelsregisterauszug",
                       issued_at=passed - timedelta(days=100))
    assert match_criterion(demand, [stale_then], {}, NOW, deadline=passed,
                           deadline_kind="angebot").status == "fehlt"


def test_passed_deadline_with_an_anomaly_is_checked_today():
    """An implausible published date may hide a door we cannot date: the
    passed plausible deadline is then not provably the last one, and
    today stays the (stricter) check."""
    from app.tenders.evidence import procedure_stichtag
    procedure = SimpleNamespace(deadline=NOW - timedelta(days=2),
                                deadline_latest=NOW - timedelta(days=2),
                                deadline_kind="angebot",
                                deadline_anomaly="Datum 2099-12-31 …")
    stichtag = procedure_stichtag(procedure, NOW)
    assert stichtag.closed is None and stichtag.at is None
    assert "nicht ausgeschlossen" in stichtag.note
    item = _item("zertifikat", "ISO 9001", {"norm": "ISO 9001"},
                 valid_until=NOW - timedelta(days=1))
    match = match_criterion(_criterion(ISO, "slc-abil-mgmt-qual"),
                            [item], {}, NOW, stichtag=stichtag)
    assert match.status == "fehlt"
    procedure.deadline_anomaly = None
    assert procedure_stichtag(procedure, NOW).closed == \
        NOW - timedelta(days=2)


def test_stichtag_labels():
    assert stichtag_for(NOW, DEADLINE, "teilnahme").label == \
        "Teilnahmeantragsfrist"
    assert stichtag_for(NOW, DEADLINE, "angebot").at == DEADLINE
    unknown = stichtag_for(NOW)
    assert unknown.at is None and "unbekannt" in unknown.note


# ------------------------------------------------ DGRL (E4b)

DGRL = ("Armaturen mit CE-Kennzeichnung gemäß Druckgeräterichtlinie "
        "2014/68/EU")


def _dgrl(quote, title):
    return match_criterion(_criterion(quote, None, "produkt", "product"),
                           [], {}, NOW, deadline=DEADLINE,
                           deadline_kind="angebot", context_text=title)


def test_ce_dgrl_on_small_water_valves_is_a_flagged_likely_over_ask():
    match = _dgrl(DGRL, "Lieferung Absperrklappen DN 80 bis DN 150 für "
                        "das Wasserwerk Nord")
    assert match.status == "beschaffbar"
    assert "wahrscheinliche Überforderung" in match.reasons
    assert "Art. 4 Abs. 3" in match.reasons
    low_pressure = _dgrl(DGRL + ", Nenndruck PN 10",
                         "Trinkwasserarmaturen")
    assert low_pressure.status == "beschaffbar"


@pytest.mark.parametrize("quote, title", [
    (DGRL, "Absperrklappen DN 300 für das Wasserwerk"),     # DN > 200
    (DGRL, "Gasarmaturen DN 100"),                          # gas
    (DGRL, "Absperrklappen DN 100 Heißwasser"),             # hot water
    (DGRL, "Armaturen DN 100 für Wasserstoff"),             # hydrogen
    (DGRL, "Absperrklappen DN 100, Wasser bis 130 °C"),     # TS > 110
    (DGRL, "Absperrklappen DN 100, Wasser 120 Grad"),       # spelled out
    (DGRL, "Absperrklappen DN 50-300 Trinkwasser"),         # range top
    (DGRL + ", PN 10/16", "Trinkwasserschieber"),           # dual PN
    (DGRL, "Armaturen DN 100"),                             # no medium
])
def test_dgrl_demand_stays_unklar_unless_small_water(quote, title):
    match = _dgrl(quote, title)
    assert match.status == "unklar", (title, match.reasons)
    assert "DGRL" in match.reasons


def test_sep_declaration_on_file_is_named_but_never_gedeckt():
    sep = _item("hersteller-zertifikat", "ARI Herstellererklärung SEP",
                {"cert": "SEP", "manufacturer": "ari"})
    match = match_criterion(
        _criterion(DGRL, None, "produkt", "product"), [sep], {}, NOW,
        deadline=DEADLINE, deadline_kind="angebot",
        context_text="Absperrklappen DN 150 Trinkwasser")
    assert match.status == "beschaffbar"
    assert "liegt vor" in match.reasons and match.evidence_id == sep.id


def test_a_second_product_cert_in_the_same_demand_is_still_checked():
    """'DVGW und CE nach DGRL' is two demands: a valid DVGW row must not
    answer the DGRL part, and the DGRL rule must not swallow a missing
    DVGW certificate."""
    quote = ("Armaturen mit DVGW-Zulassung und CE-Kennzeichnung nach "
             "Druckgeräterichtlinie")
    title = "Absperrklappen DN 100 Trinkwasser"
    dvgw = _item("hersteller-zertifikat", "DVGW Klappe",
                 {"cert": "DVGW"}, issuer="ARI",
                 valid_until=DEADLINE + timedelta(days=400))
    covered = match_criterion(
        _criterion(quote, None, "produkt", "product"), [dvgw], {}, NOW,
        deadline=DEADLINE, deadline_kind="angebot", context_text=title)
    assert covered.status == "beschaffbar"         # never gedeckt
    assert "DVGW" in covered.reasons and "DGRL" in covered.reasons
    missing = match_criterion(
        _criterion(quote, None, "produkt", "product"), [], {}, NOW,
        deadline=DEADLINE, deadline_kind="angebot", context_text=title)
    assert missing.status == "fehlt"               # DVGW not on file


def test_dgrl_in_a_reference_demand_is_not_a_product_demand():
    """The real TED Armaturen reference names the Druckgeräterichtlinie
    as the reference's field of application — a bidder demand, matched
    as a reference, never through the product DGRL rule."""
    assert demands_dgrl("im Anwendungsbereich der Druckgeräterichtlinie")
    match = match_criterion(
        _criterion("Referenzprojekt Armaturengruppe im Anwendungsbereich "
                   "des DVGW-Regelwerks oder der Druckgeräterichtlinie",
                   "slc-abil-ref-supply"),
        [], {}, NOW, deadline=DEADLINE, deadline_kind="angebot",
        context_text="Wasser DN 100")
    assert "Überforderung" not in match.reasons
    assert match.status == "fehlt"          # no reference on file


# ------------------------------------------------ DB: match_procedure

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
    s.query(EvidenceItem).filter(EvidenceItem.title.like(f"{MARK}%")) \
        .delete(synchronize_session=False)
    s.query(TenderNotice).filter(
        TenderNotice.source_notice_id.like(f"{MARK}%")).delete(
        synchronize_session=False)
    s.commit()
    s.close()


def _procedure(session, quote, code, deadline, kind):
    notice = TenderNotice(
        source="ted", source_notice_id=f"{MARK}-{uuid.uuid4().hex[:10]}",
        procedure_id=f"{MARK}-p-{uuid.uuid4().hex[:8]}",
        notice_type="competition", title="Absperrklappen",
        buyer_name="Testwerke", buyer_country="DE", cpv_codes=[],
        relevance_score=1.0, relevance_reasons="test", relevant=True,
        deadline=deadline, deadline_kind=kind)
    session.add(notice)
    session.flush()
    procedure = machine.procedure_for_notice(session, notice, "worker:t")
    session.add(TenderCriterion(
        procedure_id=procedure.id, notice_id=notice.id,
        extraction_run=uuid.uuid4(), family="eignung-technisch",
        code=code, binds="bidder", verbatim_quote=quote,
        description=None, source_tier="structured", curable=None,
        extraction="deterministic"))
    session.flush()
    return procedure


@db
def test_match_procedure_uses_the_procedures_deadline(session):
    session.add(EvidenceItem(
        kind="zertifikat", title=f"{MARK} ISO 9001",
        attributes={"norm": "ISO 9001"},
        valid_until=DEADLINE - timedelta(days=5)))
    session.flush()
    procedure = _procedure(session, ISO, "slc-abil-mgmt-qual",
                           DEADLINE, "teilnahme")
    summary = match_procedure(session, procedure, {}, now=NOW)
    assert summary.gedeckt == 0 and summary.beschaffbar == 1
    assert "Teilnahmeantragsfrist" in summary.rows[0]["reasons"]
    # determinism holds with the Stichtag in play
    again = match_procedure(session, procedure, {}, now=NOW)
    assert [(r["status"], r["reasons"]) for r in summary.rows] == \
        [(r["status"], r["reasons"]) for r in again.rows]


# ------------------------------------ Stichtag across lots and over time

def _iso_cert(session, valid_until):
    session.add(EvidenceItem(
        kind="zertifikat", title=f"{MARK} ISO 9001",
        attributes={"norm": "ISO 9001"}, valid_until=valid_until))
    session.flush()


def _runs(session, procedure) -> int:
    return len(session.execute(select(CriterionEvidence.match_run).where(
        CriterionEvidence.procedure_id == procedure.id).distinct()).all())


def test_procedure_stichtag_is_the_latest_door():
    from app.tenders.evidence import procedure_stichtag
    single = SimpleNamespace(deadline=DEADLINE, deadline_latest=DEADLINE,
                             deadline_kind="angebot")
    assert procedure_stichtag(single, NOW).at == DEADLINE
    assert procedure_stichtag(single, NOW).label == "Angebotsfrist"
    lots = SimpleNamespace(deadline=NOW - timedelta(days=2),
                           deadline_latest=DEADLINE,
                           deadline_kind="angebot")
    stichtag = procedure_stichtag(lots, NOW)
    assert stichtag.at == DEADLINE      # never 'today' while a lot is open
    assert stichtag.label == "Angebotsfrist des letzten Loses"
    closed = SimpleNamespace(deadline=NOW - timedelta(days=9),
                             deadline_latest=NOW - timedelta(days=2),
                             deadline_kind=None)
    assert procedure_stichtag(closed, NOW).at is None
    assert "abgelaufen" in procedure_stichtag(closed, NOW).note


@db
def test_multi_lot_cert_expiring_before_the_open_lot_is_never_gedeckt(
        session):
    """Earliest lot closed, a later lot open to DEADLINE, the certificate
    expires in between: the check fell back to 'today' (deadline <= now)
    and read gedeckt, while the verdict said 'weitere Lose offen'."""
    from app.tenders.gonogo import assess_procedure
    _iso_cert(session, NOW + timedelta(days=10))
    procedure = _procedure(session, ISO, "slc-abil-mgmt-qual",
                           NOW - timedelta(days=2), "angebot")
    procedure.deadline_latest = DEADLINE
    summary = match_procedure(session, procedure, {}, now=NOW)
    assert summary.gedeckt == 0 and summary.beschaffbar == 1
    reasons = summary.rows[0]["reasons"]
    assert "Erneuerung nötig" in reasons
    assert "Angebotsfrist des letzten Loses 2026-10-11" in reasons
    verdict = assess_procedure(session, procedure, {}, summary, now=NOW)
    assert "gültig vor" not in " ".join(verdict.reasons)


@db
def test_multi_lot_cert_expiring_between_the_lots_is_never_gedeckt(
        session):
    """Both lots open: a certificate valid at the first lot's deadline
    but not at the last one's must not read gedeckt for the whole
    procedure (the bid on the later lot goes in with it expired)."""
    _iso_cert(session, NOW + timedelta(days=20))
    procedure = _procedure(session, ISO, "slc-abil-mgmt-qual",
                           NOW + timedelta(days=10), "angebot")
    procedure.deadline_latest = DEADLINE
    summary = match_procedure(session, procedure, {}, now=NOW)
    assert summary.gedeckt == 0 and summary.beschaffbar == 1


def _settled(session, procedure):
    """One refresh so the procedure's deadline columns match its notices
    (deadline_latest is filled by the first recompute)."""
    from app.tenders.assess import refresh_procedure
    refresh_procedure(session, procedure, {}, now=NOW)
    session.flush()


def _notice_of(session, procedure):
    return session.execute(select(TenderNotice).where(
        TenderNotice.procedure_id == procedure.procedure_key)).scalars() \
        .one()


@db
def test_fristerstreckung_rematches_the_evidence_before_the_verdict(
        session):
    """Evidence run at deadline D1 (cert valid until D1+10d -> gedeckt),
    then a Fristerstreckung to D1+20d: the daily re-assessment moved the
    deadline and kept the old run — gedeckt, 'liegen gültig vor'."""
    from app.tenders.assess import refresh_procedure
    from app.tenders.evidence import coverage_from_rows
    from app.tenders.missing import missing_proof
    d1 = NOW + timedelta(days=10)
    _iso_cert(session, d1 + timedelta(days=10))
    procedure = _procedure(session, ISO, "slc-abil-mgmt-qual", d1,
                           "angebot")
    _settled(session, procedure)
    assert match_procedure(session, procedure, {}, now=NOW).gedeckt == 1

    _notice_of(session, procedure).deadline = d1 + timedelta(days=20)
    session.flush()
    out = refresh_procedure(session, procedure, {}, now=NOW)
    session.flush()
    assert out["deadline_changed"]
    coverage = coverage_from_rows(session, procedure)
    assert (coverage.gedeckt, coverage.beschaffbar) == (0, 1)
    assert "Erneuerung nötig" in coverage.rows[0]["reasons"]
    assert "gültig vor" not in " ".join(procedure.verdict_reasons)
    assert missing_proof(session, procedure)["counts"]["gedeckt"] == 0
    events = session.execute(select(TenderEvent).where(
        TenderEvent.procedure_id == procedure.id,
        TenderEvent.event == "evidence_run")).scalars().all()
    assert [e.detail["trigger"] for e in events] == ["deadline_recomputed"]

    # an unchanged day afterwards writes nothing
    runs = _runs(session, procedure)
    refresh_procedure(session, procedure, {}, now=NOW + timedelta(days=1))
    session.flush()
    assert _runs(session, procedure) == runs


@db
def test_corrigendum_harvest_rematches_the_evidence(session):
    """Same class via the harvest path: a newer notice (corrigendum with
    no criteria of its own) extends the deadline — harvest recomputed
    deadline and verdict from the stale run. The harvest reads the
    wall clock, so this test lives relative to it."""
    from app.tenders.assess import harvest_notice_criteria
    from app.tenders.evidence import coverage_from_rows
    base = datetime.now(timezone.utc)
    d1 = base + timedelta(days=10)
    _iso_cert(session, d1 + timedelta(days=10))
    procedure = _procedure(session, ISO, "slc-abil-mgmt-qual", d1,
                           "angebot")
    _notice_of(session, procedure).publication_date = \
        base - timedelta(days=20)
    _settled(session, procedure)
    assert match_procedure(session, procedure, {}, now=base).gedeckt == 1

    corrigendum = TenderNotice(
        source="ted", source_notice_id=f"{MARK}-{uuid.uuid4().hex[:10]}",
        procedure_id=procedure.procedure_key, notice_type="competition",
        title="Absperrklappen - Berichtigung", buyer_name="Testwerke",
        buyer_country="DE", cpv_codes=[], relevance_score=1.0,
        relevance_reasons="test", relevant=True,
        publication_date=base - timedelta(days=1),
        deadline=d1 + timedelta(days=20), deadline_kind="angebot")
    session.add(corrigendum)
    session.flush()
    harvest_notice_criteria(session, corrigendum, {})
    session.flush()
    assert procedure.deadline == d1 + timedelta(days=20)
    coverage = coverage_from_rows(session, procedure)
    assert coverage is not None
    assert (coverage.gedeckt, coverage.beschaffbar) == (0, 1)


@db
def test_unknown_deadline_rematches_once_a_cert_has_expired(session):
    """No deadline: gedeckt was checked 'at the match day'. Days later the
    certificate has expired — the daily re-assessment must not keep
    reporting it valid; on a day where nothing changed it writes
    nothing."""
    from app.tenders.assess import refresh_procedure
    from app.tenders.evidence import coverage_from_rows
    _iso_cert(session, NOW + timedelta(days=5))
    procedure = _procedure(session, ISO, "slc-abil-mgmt-qual", None, None)
    _settled(session, procedure)
    assert match_procedure(session, procedure, {}, now=NOW).gedeckt == 1

    refresh_procedure(session, procedure, {}, now=NOW + timedelta(days=1))
    session.flush()
    assert _runs(session, procedure) == 1
    refresh_procedure(session, procedure, {}, now=NOW + timedelta(days=9))
    session.flush()
    assert coverage_from_rows(session, procedure).gedeckt == 0
    assert "gültig vor" not in " ".join(procedure.verdict_reasons)


@db
def test_changed_nachweis_set_withdraws_a_package_sign_off(session):
    """The human signed off a package whose certificate was gedeckt; the
    deadline then moved past the certificate's expiry. The approved
    Nachweis set no longer holds — the sign-off must not stand."""
    from app.tenders.assess import refresh_procedure
    d1 = NOW + timedelta(days=10)
    _iso_cert(session, d1 + timedelta(days=10))
    procedure = _procedure(session, ISO, "slc-abil-mgmt-qual", d1,
                           "angebot")
    _settled(session, procedure)
    human = "chef@example.com"
    for target in (machine.P.SCREENED, machine.P.ASSESSED,
                   machine.P.DECIDED_BID,
                   machine.P.PACKAGE_DRAFT, machine.P.PACKAGE_READY):
        if procedure.status != target.value:
            machine.transition(session, procedure, target, human, {})
    match_procedure(session, procedure, {}, now=NOW)
    _notice_of(session, procedure).deadline = d1 + timedelta(days=20)
    session.flush()
    refresh_procedure(session, procedure, {}, now=NOW)
    session.flush()
    assert procedure.status == machine.P.PACKAGE_DRAFT.value


def _to_package_ready(session, procedure, human="chef@example.com"):
    for target in (machine.P.SCREENED, machine.P.ASSESSED,
                   machine.P.DECIDED_BID,
                   machine.P.PACKAGE_DRAFT, machine.P.PACKAGE_READY):
        if procedure.status != target.value:
            machine.transition(session, procedure, target, human, {})


@db
def test_sign_off_valid_at_the_deadline_survives_the_days_after(session):
    """Reproduced: signed off before deadline D, the certificate valid at
    D and run out since, the upload done but not yet recorded. The daily
    re-assessment re-checked at 'today' -> 'fehlt: abgelaufen seit …' ->
    sign-off withdrawn -> 'package_draft -> submitted' is no edge: a bid
    valid at its deadline could no longer be recorded as submitted."""
    from app.tenders.assess import refresh_procedure
    from app.tenders.evidence import coverage_from_rows
    d = NOW + timedelta(days=10)
    _iso_cert(session, d + timedelta(days=1) - timedelta(hours=6))
    procedure = _procedure(session, ISO, "slc-abil-mgmt-qual", d,
                           "angebot")
    _settled(session, procedure)
    _to_package_ready(session, procedure)
    assert match_procedure(session, procedure, {}, now=NOW).gedeckt == 1
    runs = _runs(session, procedure)
    for moment in (d - timedelta(hours=2), d + timedelta(hours=2),
                   d + timedelta(days=1), d + timedelta(days=5)):
        refresh_procedure(session, procedure, {}, now=moment)
        session.flush()
        assert procedure.status == "package_ready", moment
    assert _runs(session, procedure) == runs          # nothing changed
    coverage = coverage_from_rows(session, procedure)
    assert (coverage.gedeckt, coverage.fehlt) == (1, 0)
    machine.transition(session, procedure, machine.P.SUBMITTED,
                       "chef@example.com", {})
    assert procedure.status == "submitted"


@db
def test_changed_set_after_every_deadline_keeps_the_sign_off(session):
    """A library change after the last deadline (here: the certificate
    replaced by a renewal valid only from after it) changes the Nachweis
    set — the new run says so honestly — but the package can no longer
    change what was uploaded: the sign-off stays, and the event names
    why. While a lot is still open the same change withdraws it."""
    from app.tenders.assess import refresh_procedure
    from app.tenders.evidence import coverage_from_rows
    d = NOW + timedelta(days=10)
    _iso_cert(session, d + timedelta(days=30))
    procedure = _procedure(session, ISO, "slc-abil-mgmt-qual", d,
                           "angebot")
    _settled(session, procedure)
    _to_package_ready(session, procedure)
    assert match_procedure(session, procedure, {}, now=NOW).gedeckt == 1
    old = session.execute(select(EvidenceItem).where(
        EvidenceItem.title == f"{MARK} ISO 9001")).scalars().one()
    session.add(EvidenceItem(
        kind="zertifikat", title=f"{MARK} ISO 9001 neu",
        attributes={"norm": "ISO 9001"}, replaces=old.id,
        valid_from=d + timedelta(days=3),
        valid_until=d + timedelta(days=900)))
    session.flush()
    refresh_procedure(session, procedure, {}, now=d + timedelta(days=4))
    session.flush()
    assert coverage_from_rows(session, procedure).gedeckt == 0
    assert procedure.status == "package_ready"
    runs = session.execute(select(TenderEvent).where(
        TenderEvent.procedure_id == procedure.id,
        TenderEvent.event == "evidence_run").order_by(
        TenderEvent.created_at)).scalars().all()
    assert "bleibt" in runs[-1].detail["freigabe"]


@db
def test_changed_set_withdraws_while_a_later_lot_is_open(session):
    """Earliest lot closed, the last one open: the bid is live, so a
    changed Nachweis set still withdraws the sign-off."""
    from app.tenders.assess import _current_coverage
    d = NOW + timedelta(days=10)
    _iso_cert(session, d + timedelta(days=30))
    procedure = _procedure(session, ISO, "slc-abil-mgmt-qual", d,
                           "angebot")
    _settled(session, procedure)
    _to_package_ready(session, procedure)
    assert match_procedure(session, procedure, {}, now=NOW).gedeckt == 1
    procedure.deadline_latest = d + timedelta(days=40)     # Los 2
    session.flush()
    # the Stichtag moved to the open lot, the certificate expires first
    coverage = _current_coverage(session, procedure, {},
                                 d + timedelta(days=1), True)
    assert (coverage.gedeckt, coverage.beschaffbar) == (0, 1)
    assert procedure.status == "package_draft"
