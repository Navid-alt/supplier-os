"""T5 evidence matcher: the reliability mandate as tests.

Three pinned properties: (1) determinism — identical inputs produce
identical rows across runs; (2) zero-false-gedeckt — the forbidden
error class: expired certs, under-coverage insurance, wrong-family or
under-dimensioned references must NEVER show gedeckt; (3) every status
carries German reasons. Plus the demand parsers (freshness grammar,
EUR amounts, dimension floors) as pure functions."""

import uuid
from datetime import datetime, timedelta, timezone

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
    current_evidence,
    match_procedure,
    parse_amounts_eur,
    parse_freshness,
    parse_min_dimensions,
)

try:
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

pytestmark = pytest.mark.skipif(not DB, reason="no database reachable")

MARK = "t5test"
NOW = datetime(2026, 8, 7, 12, 0, tzinfo=timezone.utc)


# ------------------------------------------------- demand parsers (pure)

def test_freshness_grammar():
    quarter = parse_freshness("Auszug, nicht älter als drei Monate")
    assert quarter == timedelta(days=90)
    assert parse_freshness("nicht aelter als 6 Monate") == \
        timedelta(days=180)
    assert parse_freshness("nicht älter als zwei Wochen") == \
        timedelta(days=14)
    assert parse_freshness("ein aktueller Auszug") is None
    assert parse_freshness("") is None


def test_amounts_and_dimensions():
    amounts = parse_amounts_eur(
        "Deckungssummen von mindestens 3 Mio. EUR und 1.000.000 EUR")
    assert amounts == [3_000_000, 1_000_000]
    assert parse_amounts_eur("Erklärung zu § 19 Abs. 3 MiLoG") == []
    floors = parse_min_dimensions(
        "Nenndruck ≥ PN 16 und einer Nennweite DN ≥ 300")
    assert floors == {"pn": 16, "dn": 300}


# ------------------------------------------------- DB fixtures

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


def _procedure(session, criteria_texts_and_codes):
    notice = TenderNotice(
        source="ted", source_notice_id=f"{MARK}-{uuid.uuid4().hex[:10]}",
        procedure_id=f"{MARK}-p-{uuid.uuid4().hex[:8]}",
        notice_type="competition", title="Test", buyer_name="Testwerke",
        buyer_country="DE", cpv_codes=[], relevance_score=1.0,
        relevance_reasons="test", relevant=True)
    session.add(notice)
    session.flush()
    procedure = machine.procedure_for_notice(session, notice, "worker:t")
    run = uuid.uuid4()
    for quote, code, family, binds in criteria_texts_and_codes:
        session.add(TenderCriterion(
            procedure_id=procedure.id, notice_id=notice.id,
            extraction_run=run, family=family, code=code, binds=binds,
            verbatim_quote=quote, description=None,
            source_tier="structured", curable=None,
            extraction="deterministic"))
    session.flush()
    return procedure


def _evidence(session, kind, title, attrs=None, valid_until=None,
              issued_at=None):
    item = EvidenceItem(
        kind=kind, title=f"{MARK} {title}", attributes=attrs or {},
        valid_until=valid_until, issued_at=issued_at)
    session.add(item)
    session.flush()
    return item


# ------------------------------------------------- forbidden errors

def test_expired_certificate_never_gedeckt(session):
    _evidence(session, "zertifikat", "ISO 9001",
              valid_until=NOW - timedelta(days=10))
    procedure = _procedure(session, [(
        "Zertifikat nach DIN EN ISO 9001", None,
        "eignung-technisch", "bidder")])
    summary = match_procedure(session, procedure, {}, now=NOW)
    assert summary.gedeckt == 0
    assert summary.fehlt == 1
    assert "abgelaufen" in summary.rows[0]["reasons"]


def test_under_coverage_insurance_never_gedeckt(session):
    _evidence(session, "versicherung", "Haftpflicht",
              attrs={"deckung_eur": 3_000_000})
    procedure = _procedure(session, [(
        "Betriebshaftpflichtversicherung mit Deckungssummen von "
        "mindestens 5 Mio. EUR", "slc-stand-ins",
        "eignung-wirtschaftlich", "bidder")])
    summary = match_procedure(session, procedure, {}, now=NOW)
    assert summary.gedeckt == 0
    assert summary.fehlt == 1
    assert "unter" in summary.rows[0]["reasons"]
    assert "Aufstockung" in summary.rows[0]["reasons"]   # escape hatch


def test_wrong_family_reference_never_gedeckt(session):
    _evidence(session, "referenz", "Pumpen 2022",
              attrs={"families": ["pumpe"], "dn_max": 500})
    procedure = _procedure(session, [(
        "Referenzen über die Lieferung von Absperrklappen DN ≥ 300",
        "slc-abil-ref-supply", "eignung-technisch", "bidder")])
    summary = match_procedure(session, procedure, {}, now=NOW)
    assert summary.gedeckt == 0


def test_under_dimensioned_reference_never_gedeckt(session):
    _evidence(session, "referenz", "Klappen klein",
              attrs={"families": ["absperrklappe"], "dn_max": 150,
                     "pn": [16]})
    procedure = _procedure(session, [(
        "Referenz: Lieferung von Absperrklappen, Nennweite DN ≥ 300",
        "slc-abil-ref-supply", "eignung-technisch", "bidder")])
    summary = match_procedure(session, procedure, {}, now=NOW)
    assert summary.gedeckt == 0
    assert "unter" in summary.rows[0]["reasons"]


def test_stale_freshness_never_gedeckt_and_unparsed_freshness_unklar(
        session):
    _evidence(session, "registrierung", "HR-Auszug",
              issued_at=NOW - timedelta(days=200))
    old = _procedure(session, [(
        "Handelsregisterauszug, nicht älter als drei Monate", None,
        "eignung-befugt", "bidder")])
    summary = match_procedure(session, old, {}, now=NOW)
    assert summary.gedeckt == 0 and summary.fehlt == 1
    weird = _procedure(session, [(
        "Handelsregisterauszug, nicht älter als etliche Monate", None,
        "eignung-befugt", "bidder")])
    summary = match_procedure(session, weird, {}, now=NOW)
    assert summary.gedeckt == 0 and summary.unklar == 1


# ------------------------------------------------- positive paths

def test_good_evidence_is_gedeckt_with_reasons(session):
    _evidence(session, "versicherung", "Haftpflicht gross",
              attrs={"deckung_eur": 5_000_000})
    _evidence(session, "referenz", "Klappen gross",
              attrs={"families": ["absperrklappe"], "dn_max": 400,
                     "pn": [16]})
    _evidence(session, "registrierung", "Handelsregisterauszug frisch",
              issued_at=NOW - timedelta(days=20))
    procedure = _procedure(session, [
        ("Betriebshaftpflicht mit mindestens 5 Mio. EUR Deckung",
         "slc-stand-ins", "eignung-wirtschaftlich", "bidder"),
        ("Referenz Lieferung Absperrklappen DN ≥ 300",
         "slc-abil-ref-supply", "eignung-technisch", "bidder"),
        ("Handelsregisterauszug, nicht älter als drei Monate",
         "slc-suit-reg-trade", "eignung-befugt", "bidder"),
    ])
    summary = match_procedure(session, procedure, {}, now=NOW)
    assert summary.gedeckt == 3
    assert all(r["reasons"] for r in summary.rows)


def test_producible_declarations_and_manufacturer_pass_through(session):
    procedure = _procedure(session, [
        ("Eigenerklärung zum Nichtvorliegen von Ausschlussgründen nach "
         "§§ 123 und 124 GWB", None, "ausschluss", "bidder"),
        ("Armaturen mit DVGW-Baumusterprüfung nach EN 1074", None,
         "produkt", "product"),
    ])
    profile = {"manufacturer_certs": {"ari": ["DVGW", "GSK"]}}
    summary = match_procedure(session, procedure, profile, now=NOW)
    assert summary.beschaffbar == 2
    assert "ari" in " ".join(r["reasons"] for r in summary.rows)


def test_blocked_profile_fact_is_fehlt(session):
    _evidence(session, "eigenerklaerung", "Russland-Erklärung",
              attrs={"profile_fact": "russia_declaration_clean"})
    procedure = _procedure(session, [(
        "Eigenerklärung zur Verordnung (EU) Nr. 833/2014", None,
        "ausschluss", "bidder")])
    summary = match_procedure(
        session, procedure, {"russia_declaration_clean": False}, now=NOW)
    assert summary.fehlt == 1


# ------------------------------------------------- determinism

def test_identical_runs_produce_identical_rows(session):
    _evidence(session, "versicherung", "Haftpflicht",
              attrs={"deckung_eur": 5_000_000})
    _evidence(session, "referenz", "Klappen",
              attrs={"families": ["absperrklappe"], "dn_max": 400})
    procedure = _procedure(session, [
        ("Betriebshaftpflicht mindestens 3 Mio. EUR", "slc-stand-ins",
         "eignung-wirtschaftlich", "bidder"),
        ("Referenz Absperrklappen DN ≥ 300", "slc-abil-ref-supply",
         "eignung-technisch", "bidder"),
        ("Handelsregisterauszug", None, "eignung-befugt", "bidder"),
    ])
    first = match_procedure(session, procedure, {}, now=NOW)
    second = match_procedure(session, procedure, {}, now=NOW)
    a = [(r["status"], r["reasons"], r["family"]) for r in first.rows]
    b = [(r["status"], r["reasons"], r["family"]) for r in second.rows]
    assert a == b
    runs = session.execute(select(
        CriterionEvidence.match_run).where(
        CriterionEvidence.procedure_id == procedure.id).distinct()
    ).scalars().all()
    assert len(runs) == 2      # both runs persisted, INSERT-only


def test_renewal_supersedes_via_insert_only(session):
    old = _evidence(session, "zertifikat", "ISO alt",
                    valid_until=NOW - timedelta(days=1))
    new = EvidenceItem(kind="zertifikat", title=f"{MARK} ISO neu",
                       attributes={}, replaces=old.id,
                       valid_until=NOW + timedelta(days=365))
    session.add(new)
    session.flush()
    current = [e for e in current_evidence(session)
               if e.title.startswith(MARK)]
    assert [e.title for e in current] == [f"{MARK} ISO neu"]


# --------------------------------------- review-hardening pins (T5)

def test_cross_norm_certificate_never_gedeckt(session):
    """The forbidden find: an ISO 9001 row must NOT cover an ISO 14001
    demand — kind alone never suffices, the designator must appear on
    the evidence row."""
    _evidence(session, "zertifikat", "ISO 9001 TUEV",
              attrs={"norm": "ISO 9001"})
    procedure = _procedure(session, [(
        "Zertifiziertes Umweltmanagementsystem nach DIN EN ISO 14001",
        "slc-abil-mgmt-env", "eignung-technisch", "bidder")])
    summary = match_procedure(session, procedure, {}, now=NOW)
    assert summary.gedeckt == 0
    assert summary.unklar == 1
    assert "14001" in summary.rows[0]["reasons"] \
        or "umweltmanagement" in summary.rows[0]["reasons"]
    _evidence(session, "zertifikat", "ISO 14001 Zert",
              attrs={"norm": "ISO 14001"})
    summary = match_procedure(session, procedure, {}, now=NOW)
    assert summary.gedeckt == 1


def test_prefix_teur_and_comma_amounts_parse():
    assert parse_amounts_eur("EUR 3.000.000 je Schadensfall") == \
        [3_000_000]
    assert parse_amounts_eur("Deckungssumme 3.000 TEUR") == [3_000_000]
    assert parse_amounts_eur("1.000.000,00 EUR") == [1_000_000]
    assert parse_amounts_eur("5 Mio. Deckungssumme") == [5_000_000]


def test_unparseable_deckungssumme_caps_at_unklar(session):
    """Amount hinted ('Deckungssumme') but no parseable number: the
    insurance must NOT pass on kind alone."""
    _evidence(session, "versicherung", "Haftpflicht klein",
              attrs={"deckung_eur": 500_000})
    procedure = _procedure(session, [(
        "Berufshaftpflichtversicherung mit branchenüblicher "
        "Deckungssumme", "slc-stand-ins", "eignung-wirtschaftlich",
        "bidder")])
    summary = match_procedure(session, procedure, {}, now=NOW)
    assert summary.gedeckt == 0
    assert summary.unklar == 1


def test_valid_from_in_future_never_gedeckt(session):
    from datetime import timedelta as _td
    item = EvidenceItem(
        kind="zertifikat", title=f"{MARK} ISO 9001 neu",
        attributes={"norm": "ISO 9001"},
        valid_from=NOW + _td(days=30))
    session.add(item)
    session.flush()
    procedure = _procedure(session, [(
        "Zertifikat nach DIN EN ISO 9001", "slc-abil-mgmt-qual",
        "eignung-technisch", "bidder")])
    summary = match_procedure(session, procedure, {}, now=NOW)
    assert summary.gedeckt == 0
    assert "noch nicht gültig" in summary.rows[0]["reasons"]


def test_second_adequate_policy_found_after_small_one(session):
    _evidence(session, "versicherung", "Haftpflicht klein",
              attrs={"deckung_eur": 500_000})
    _evidence(session, "versicherung", "Haftpflicht gross",
              attrs={"deckung_eur": 5_000_000})
    procedure = _procedure(session, [(
        "Betriebshaftpflicht mit Deckungssumme von mindestens "
        "3 Mio. EUR", "slc-stand-ins", "eignung-wirtschaftlich",
        "bidder")])
    summary = match_procedure(session, procedure, {}, now=NOW)
    assert summary.gedeckt == 1
    assert "gross" in summary.rows[0]["reasons"]


def test_blocked_topic_template_does_not_poison_other_declarations(
        session):
    _evidence(session, "eigenerklaerung", "Russland-Vorlage",
              attrs={"profile_fact": "russia_declaration_clean",
                     "topic": "russland 833/2014"})
    procedure = _procedure(session, [
        ("Eigenerklärung zur Verordnung (EU) Nr. 833/2014", None,
         "ausschluss", "bidder"),
        ("Erklärung zu § 19 Abs. 3 MiLoG ist abzugeben", None,
         "formal", "bidder"),
    ])
    summary = match_procedure(
        session, procedure, {"russia_declaration_clean": False}, now=NOW)
    statuses = sorted(r["status"] for r in summary.rows)
    assert statuses == ["beschaffbar", "fehlt"]   # MiLoG unpoisoned


def test_unsplit_prose_block_is_unklar_never_matched(session):
    procedure = _procedure(session, [(
        "Verlangte Nachweise: Referenzen, Handelsregisterauszug, "
        "ISO 9001", None, "sonstig", "bidder")])
    criterion = session.execute(select(TenderCriterion).where(
        TenderCriterion.procedure_id == procedure.id)).scalars().first()
    criterion.source_tier = "notice-prose"
    session.flush()
    _evidence(session, "referenz", "irgendwas",
              attrs={"families": ["absperrklappe"]})
    summary = match_procedure(session, procedure, {}, now=NOW)
    assert summary.gedeckt == 0
    assert summary.unklar == 1
    assert "Prosa-Block" in summary.rows[0]["reasons"]


def test_expanded_freshness_hints():
    from app.tenders.evidence import has_freshness_hint
    assert has_freshness_hint("jünger als sechs Monate")
    assert has_freshness_hint("höchstens drei Jahre alt")
    assert has_freshness_hint("ein aktueller Auszug")
    assert not has_freshness_hint("Nachweis der Eintragung")
    assert parse_freshness("jünger als sechs Monate") == \
        timedelta(days=180)


def test_coverage_reconstruction_matches_last_run(session):
    from app.tenders.evidence import coverage_from_rows
    _evidence(session, "versicherung", "Haftpflicht",
              attrs={"deckung_eur": 5_000_000})
    procedure = _procedure(session, [(
        "Betriebshaftpflicht mindestens 3 Mio. EUR", "slc-stand-ins",
        "eignung-wirtschaftlich", "bidder")])
    live = match_procedure(session, procedure, {}, now=NOW)
    rebuilt = coverage_from_rows(session, procedure)
    assert (rebuilt.gedeckt, rebuilt.beschaffbar, rebuilt.fehlt,
            rebuilt.unklar) == (live.gedeckt, live.beschaffbar,
                                live.fehlt, live.unklar)


def test_replaces_fork_is_rejected_by_schema(session):
    old = _evidence(session, "zertifikat", "ISO alt")
    session.add(EvidenceItem(kind="zertifikat",
                             title=f"{MARK} ISO neu-a", attributes={},
                             replaces=old.id))
    session.flush()
    import sqlalchemy.exc
    with pytest.raises(sqlalchemy.exc.IntegrityError), session.begin_nested():
        session.add(EvidenceItem(kind="zertifikat",
                                 title=f"{MARK} ISO neu-b",
                                 attributes={}, replaces=old.id))
        session.flush()


def test_compound_aktuell_demands_are_never_invisible():
    """German compounds hid the freshness demand: 'Aktueller
    Handelsregisterauszug' matched no hint noun, so the age check was
    skipped and a stale-but-unexpired document read as gedeckt — the
    forbidden error class. Measured on real criteria: 5/499 recovered,
    'Aktueller HRB-Auszug' among them."""
    from app.tenders.evidence import has_freshness_hint
    for demand in ("Aktueller Handelsregisterauszug",
                   "Aktuelle Unbedenklichkeitsbescheinigung der Krankenkasse",
                   "Aktueller HRB-Auszug",
                   "Bescheinigung neueren Datums",
                   "aktuell gültige Betriebshaftpflichtversicherung"):
        assert has_freshness_hint(demand), demand
    # no false hint on wording without any recency demand
    assert not has_freshness_hint("Nachweis über die Eintragung im "
                                  "Berufsregister")


def test_delegated_adequacy_amount_is_flagged_not_passed():
    """'in angemessener Höhe' demands an adequacy judgment with no number
    to compare — that judgment belongs to a human (unklar), never to a
    silent pass."""
    from app.tenders.evidence import has_amount_hint, parse_amounts_eur
    demand = "Betriebshaftpflichtversicherung in angemessener Höhe"
    assert has_amount_hint(demand)
    assert parse_amounts_eur(demand) == []


def test_reassess_keeps_the_evidence_coverage(session):
    """assess_procedure(coverage=None) recomputes the verdict as if the
    evidence library had never been consulted. --reassess did exactly
    that, erasing the Nachweis flags a prior --evidence run established:
    measured on the real DB, one procedure flipped from 'unknown' back to
    a clean 'go'."""
    from app.tenders.evidence import coverage_from_rows
    from app.tenders.gonogo import assess_procedure

    procedure = _procedure(session, [(
        "Zertifikat nach DIN EN ISO 9001 ist vorzulegen", None,
        "eignung-technisch", "bidder")])
    procedure.deadline = NOW + timedelta(days=30)
    match_procedure(session, procedure, {}, now=NOW)
    session.flush()

    coverage = coverage_from_rows(session, procedure)
    assert coverage is not None and coverage.gedeckt == 0

    blind = assess_procedure(session, procedure, {})
    informed = assess_procedure(session, procedure, {}, coverage=coverage)
    joined = (informed.reasons if isinstance(informed.reasons, str)
              else " ".join(informed.reasons))
    assert "Nachweis" in joined
    assert informed.verdict in ("conditional", "unknown", "no-go")
    # the evidence finding must actually reach the verdict: dropping the
    # coverage silently changed both the wording and the verdict, which
    # is what made --reassess undo an --evidence run
    blind_reasons = (blind.reasons if isinstance(blind.reasons, str)
                     else " ".join(blind.reasons))
    assert "Nachweis" not in blind_reasons
    assert (informed.verdict, joined) != (blind.verdict, blind_reasons)


def test_reference_recency_demand_is_enforced(session):
    """'Referenzen aus den letzten drei Jahren' is THE standard German
    recency phrasing — unparsed and unhinted it made the age check
    vanish, so a twelve-year-old reference read as gedeckt."""
    _evidence(session, "referenz", "Klappen alt",
              attrs={"families": ["absperrklappe"], "dn_max": 400,
                     "pn": [16]},
              issued_at=NOW - timedelta(days=12 * 365))
    procedure = _procedure(session, [(
        "Referenzen aus den letzten drei Jahren über die Lieferung von "
        "Absperrklappen DN ≥ 300", "slc-abil-ref-supply",
        "eignung-technisch", "bidder")])
    summary = match_procedure(session, procedure, {}, now=NOW)
    assert summary.gedeckt == 0
    assert summary.fehlt == 1


def test_demanded_reference_count_is_not_satisfied_by_one(session):
    """'mindestens drei Referenzen' answered by a single matching row
    put a three-project track record into the bid that we never showed."""
    _evidence(session, "referenz", "Klappen A",
              attrs={"families": ["absperrklappe"], "dn_max": 400,
                     "pn": [16]}, issued_at=NOW - timedelta(days=200))
    procedure = _procedure(session, [(
        "mindestens drei Referenzen über die Lieferung von "
        "Absperrklappen DN ≥ 300", "slc-abil-ref-supply",
        "eignung-technisch", "bidder")])
    summary = match_procedure(session, procedure, {}, now=NOW)
    assert summary.gedeckt == 0
    assert summary.fehlt == 1
    assert "von 3" in summary.rows[0]["reasons"]

    # three suitable references DO satisfy it
    for name in ("Klappen B", "Klappen C"):
        _evidence(session, "referenz", name,
                  attrs={"families": ["absperrklappe"], "dn_max": 400,
                         "pn": [16]}, issued_at=NOW - timedelta(days=200))
    again = _procedure(session, [(
        "mindestens drei Referenzen über die Lieferung von "
        "Absperrklappen DN ≥ 300", "slc-abil-ref-supply",
        "eignung-technisch", "bidder")])
    summary = match_procedure(session, again, {}, now=NOW)
    assert summary.gedeckt == 1


def test_sufficient_sum_on_the_wrong_policy_is_never_gedeckt(session):
    """The amount branch returned gedeckt on kind+amount alone, while
    the generic path already refused exactly that (ISO 9001 for an ISO
    14001 demand). A big enough sum on an unrelated policy is not
    coverage."""
    _evidence(session, "versicherung", "Rechtsschutzversicherung",
              attrs={"deckung_eur": 10_000_000})
    procedure = _procedure(session, [(
        "Betriebshaftpflichtversicherung mit mindestens 5 Mio. EUR "
        "Deckungssumme", None, "eignung-wirtschaftlich", "bidder")])
    summary = match_procedure(session, procedure, {}, now=NOW)
    assert summary.gedeckt == 0
    assert summary.unklar == 1


def test_stale_coverage_does_not_suppress_the_gonogo_scans(session):
    """The engine treats 'coverage present' as proof the library was
    consulted and skips its own cert/Referenz/PQ scans. A match run that
    predates newly ingested criteria left those demands assessed by
    NOBODY — absent from the verdict, so a procedure could read 'go'
    with an unexamined ISO 9001 demand in it."""
    import uuid as _uuid

    from app.models import TenderCriterion
    from app.tenders.evidence import coverage_from_rows

    _evidence(session, "zertifikat", "ISO 9001 Zertifikat",
              attrs={"norm": "ISO 9001"})
    procedure = _procedure(session, [(
        "Zertifikat nach DIN EN ISO 9001", None,
        "eignung-technisch", "bidder")])
    match_procedure(session, procedure, {}, now=NOW)
    session.flush()
    assert coverage_from_rows(session, procedure) is not None

    # a document ingest adds a criterion the match run never saw
    from app.tenders.evidence import authoritative_criteria
    notice_id = next(iter(authoritative_criteria(session, procedure))).notice_id
    session.add(TenderCriterion(
        procedure_id=procedure.id, notice_id=notice_id,
        extraction_run=_uuid.uuid4(), family="eignung-technisch",
        code=None, binds="bidder",
        verbatim_quote="Zertifikat nach ISO 14001 ist vorzulegen",
        description=None, source_tier="document", curable=None,
        extraction="deterministic"))
    session.flush()

    assert coverage_from_rows(session, procedure) is None


def test_compound_nachweis_block_is_never_gedeckt_by_one_row(session):
    """A real enercity notice (TED 626044-2026) carries register extract,
    declarations and insurance in ONE structured criterion text. The
    insurance row covered its amount, and the whole block — the
    Gewerbeanmeldung included — read 'gedeckt'. One row proves one kind:
    a compound demand is unklar, the partial finding named."""
    _evidence(session, "versicherung", "Haftpflicht",
              attrs={"deckung_eur": 5_000_000})
    _evidence(session, "zertifikat", "ISO 9001")
    procedure = _procedure(session, [
        ("Anmeldungs- bzw. Eintragungsbescheinigung zum Nachweis der "
         "Gewerbeanmeldung bzw. Eintragung ins Handelsregister. Der "
         "Bewerber erklärt, dass er die Vorgaben des Mindestlohngesetzes "
         "(MiLoG) einhält. Nachweis einer Betriebshaftpflichtversicherung "
         "mit einer Deckung von mindestens 2,5 Mio. EUR je Schadensfall.",
         "slc-stand-other", "eignung-wirtschaftlich", "bidder"),
        ("Zertifiziertes Qualitätsmanagementsystem nach DIN EN ISO 9001",
         "slc-abil-qual-inst", "eignung-technisch", "bidder")])
    summary = match_procedure(session, procedure, {}, now=NOW)
    by_quote = {row["quote"][:12]: row for row in summary.rows}
    block = by_quote["Anmeldungs- "]
    assert block["status"] == "unklar"
    assert "mehrere Nachweisarten" in block["reasons"]
    assert "Teilbefund" in block["reasons"]
    # a single-kind demand is untouched
    assert by_quote["Zertifiziert"]["status"] == "gedeckt"


def test_twin_notices_count_each_criterion_once(session):
    """A DE procedure above the EU threshold is published on TED and on
    DÖE from the same eForms XML: two notices, one procedure. Both
    harvests landed in the Nachweis-Check — every demand twice, the
    fehlt/prüfen counts in the verdict doubled (real: enercity
    626044-2026 + its DÖE twin). Identical content counts once; a
    different text and each notice's none-found marker survive."""
    from app.tenders.evidence import authoritative_criteria
    shared = ("Zertifikat nach DIN EN ISO 9001", "slc-abil-qual-inst",
              "eignung-technisch", "bidder")
    procedure = _procedure(session, [shared])
    twin = TenderNotice(
        source="doee", source_notice_id=f"{MARK}-{uuid.uuid4().hex[:10]}",
        procedure_id=procedure.procedure_key, notice_type="competition",
        title="Test", buyer_name="Testwerke", buyer_country="DE",
        cpv_codes=[], relevance_score=1.0, relevance_reasons="test",
        relevant=True)
    session.add(twin)
    session.flush()
    run = uuid.uuid4()
    for quote, code in ((shared[0], shared[1]),                # the copy
                        ("  zertifikat nach DIN EN ISO   9001 ", shared[1]),
                        ("Zertifikat nach DIN EN ISO 14001", shared[1])):
        session.add(TenderCriterion(
            procedure_id=procedure.id, notice_id=twin.id,
            extraction_run=run, family="eignung-technisch", code=code,
            binds="bidder", verbatim_quote=quote, description=None,
            source_tier="structured", curable=None,
            extraction="deterministic"))
    session.flush()

    quotes = sorted(c.verbatim_quote
                    for c in authoritative_criteria(session, procedure))
    assert quotes == ["Zertifikat nach DIN EN ISO 14001",
                      "Zertifikat nach DIN EN ISO 9001"]
    # the kept row is the OLDEST copy: stable as further twins arrive
    kept = next(c for c in authoritative_criteria(session, procedure)
                if c.verbatim_quote.endswith("9001"))
    assert kept.notice_id != twin.id


def test_pre_1_12_exclusion_codes_count_once_beside_their_successor(
        session):
    """The same DE procedure: TED copy on SDK 1.13 (exg-crim-part,
    label 'Beteiligung an einer kriminellen Vereinigung'), DÖE copy on
    an older SDK (crime-org, the old label). One ground, one row."""
    from app.tenders.codelists import (
        EXCLUSION_GROUND_LABELS,
        EXCLUSION_GROUND_SUCCESSOR,
    )
    from app.tenders.evidence import authoritative_criteria
    assert set(EXCLUSION_GROUND_SUCCESSOR) | set(
        EXCLUSION_GROUND_SUCCESSOR.values()) <= set(EXCLUSION_GROUND_LABELS)
    procedure = _procedure(session, [])
    notices = session.execute(select(TenderNotice).where(
        TenderNotice.procedure_id == procedure.procedure_key)).scalars().all()
    twin = TenderNotice(
        source="doee", source_notice_id=f"{MARK}-{uuid.uuid4().hex[:10]}",
        procedure_id=procedure.procedure_key, notice_type="competition",
        title="Test", buyer_name="Testwerke", buyer_country="DE",
        cpv_codes=[], relevance_score=1.0, relevance_reasons="test",
        relevant=True)
    session.add(twin)
    session.flush()
    for notice, code, label in (
            (notices[0], "exg-crim-part",
             EXCLUSION_GROUND_LABELS["exg-crim-part"]),
            (twin, "crime-org", EXCLUSION_GROUND_LABELS["crime-org"]),
            (twin, "tax-pay", EXCLUSION_GROUND_LABELS["tax-pay"])):
        session.add(TenderCriterion(
            procedure_id=procedure.id, notice_id=notice.id,
            extraction_run=uuid.uuid4(), family="ausschluss", code=code,
            binds="bidder", verbatim_quote=None, description=label,
            source_tier="structured", curable=None,
            extraction="deterministic"))
        session.flush()
    codes = sorted(c.code for c in authoritative_criteria(session, procedure))
    assert codes == ["exg-crim-part", "tax-pay"]
