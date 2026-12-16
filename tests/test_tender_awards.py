"""T2 winner intelligence: per-source award extraction on real payloads,
the three-tier expiry (never guessed), ingest idempotency, and the
frameworks report's section semantics."""

import json
import pathlib
from datetime import datetime, timezone

import pytest
from sqlalchemy import text

from app.tenders import awards
from app.tenders.awards import (
    _duration_months,
    _from_doee,
    _from_kerndaten,
    _from_ted,
    compute_expiry,
)

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "tenders"

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False


# ------------------------------------------------------------- expiry

def test_expiry_tiers_never_guess():
    explicit = datetime(2027, 6, 30, tzinfo=timezone.utc)
    start = datetime(2024, 1, 31, tzinfo=timezone.utc)
    assert compute_expiry(start, explicit, 48) == (explicit, "explizit")
    end, basis = compute_expiry(start, None, 13)
    assert basis == "berechnet"
    assert (end.year, end.month, end.day) == (2025, 2, 28)  # month clamped
    assert compute_expiry(start, None, None) == (None, None)
    assert compute_expiry(None, None, 48) == (None, None)


def test_duration_units_unknown_is_dropped():
    assert _duration_months(24, "MONTH") == 24
    assert _duration_months(4, "YEAR") == 48
    assert _duration_months(90, "DAY") == 3
    assert _duration_months(2, "FORTNIGHT") is None     # never interpreted
    assert _duration_months("x", "MONTH") is None


# -------------------------------------------------------- extraction

def test_kerndaten_award_extraction():
    xml = (FIXTURES / "kerndaten_award.xml").read_text(encoding="utf-8")
    rows = _from_kerndaten(xml)
    assert len(rows) == 1
    award = rows[0]
    assert award["winner_name"].startswith("WIFO")
    assert str(award["value"]) == "61374.0"
    assert award["currency"] == "EUR"
    assert award["award_date"].date().isoformat() == "2026-02-03"
    assert award["duration_months"] == 24
    assert award["framework"] is None       # not in Kerndaten vocabulary


def test_ted_award_extraction():
    payload = json.loads((FIXTURES / "ted_result.json")
                         .read_text(encoding="utf-8"))
    rows = _from_ted(payload)
    assert len(rows) == 1
    award = rows[0]
    assert award["winner_name"] and " · " in award["winner_name"]  # 5 lots
    assert str(award["value"]) == "300755"
    assert award["framework"] is False      # all lots "none"


def test_ted_contract_end_takes_latest_lot():
    """Deadlines take the earliest lot; contract ENDS the LATEST — a
    renewal report must not drop an award while its longest lot runs."""
    rows = _from_ted({
        "winner-name": {"deu": ["Hawle"]},
        "contract-duration-end-date-lot": ["2026-12-31+01:00",
                                           "2030-12-31+01:00"]})
    assert rows[0]["contract_end"].year == 2030


def test_ted_multi_lot_duration_is_never_paired_across_lots():
    """Earliest start + lot-0 duration would fabricate a computed date;
    with more than one lot both stay empty."""
    rows = _from_ted({
        "winner-name": {"deu": ["Hawle"]},
        "contract-duration-start-date-lot": ["2026-01-01+01:00",
                                             "2025-06-01+02:00"],
        "duration-period-value-lot": ["12", "48"],
        "duration-period-unit-lot": ["MONTH", "MONTH"]})
    assert rows[0]["contract_start"] is None
    assert rows[0]["duration_months"] is None


def test_ted_value_and_currency_travel_as_a_pair():
    rows = _from_ted({
        "winner-name": {"deu": ["Hawle"]},
        "result-value-notice": "300755",
        "result-value-cur-notice": "EUR",
        "total-value-cur": ["USD"]})       # stray cur without its value
    assert str(rows[0]["value"]) == "300755"
    assert rows[0]["currency"] == "EUR"    # never the mismatched USD


def test_doee_award_extraction():
    rows = _from_doee({
        "winners": ["Düker GmbH", "HTI Hortmann KG"],
        "contracts": [{"contractIdentifier": "c1",
                       "winnerDecisionDate": "2026-05-12",
                       "contractConclusionDate": "2026-06-01",
                       "contractFrameworkAgreement": "true"}],
        "notice_result": {"noticeValue": "480000",
                          "noticeValueCurrency": "EUR"},
        "durations": [{"lotIdentifier": "", "durationStartDate": "2026-07-01",
                       "durationPeriod": "48", "durationPeriodUnit": "MONTH",
                       "durationEndDate": ""}],
    })
    assert len(rows) == 1
    award = rows[0]
    assert award["winner_name"] == "Düker GmbH · HTI Hortmann KG"
    assert award["framework"] is True
    assert award["award_date"].date().isoformat() == "2026-05-12"
    assert award["duration_months"] == 48
    assert str(award["value"]) == "480000"


def test_doee_framework_false_is_false_never_substring_true():
    """BT-768 'false' contains the substring 'fa' — the exact-value
    mapping must classify it False (it printed 'Rahmen: Ja' before)."""
    rows = _from_doee({"winners": ["X GmbH"], "contracts": [
        {"contractFrameworkAgreement": "false"}]})
    assert rows[0]["framework"] is False
    rows = _from_doee({"winners": ["X GmbH"], "contracts": [
        {"contractFrameworkAgreement": "fa-wo-rc"}]})
    assert rows[0]["framework"] is True
    rows = _from_doee({"winners": ["X GmbH"], "contracts": [
        {"contractFrameworkAgreement": "weird-code"}]})
    assert rows[0]["framework"] is None    # unknown vocab: never guessed


def test_doee_duration_fields_come_from_one_row():
    """Independent per-column harvesting paired lot A's number with lot
    B's unit; several lot rows without a notice-level row stay empty."""
    rows = _from_doee({"winners": ["X"], "contracts": [], "durations": [
        {"lotIdentifier": "LOT-1", "durationPeriod": "48",
         "durationPeriodUnit": "", "durationStartDate": "2026-01-01"},
        {"lotIdentifier": "LOT-2", "durationPeriod": "6",
         "durationPeriodUnit": "MONTH", "durationEndDate": "2026-07-01"}]})
    award = rows[0]
    assert award["duration_months"] is None
    assert award["contract_start"] is None
    assert award["contract_end"] is None


# --------------------------------------------------- ingest + report

@pytest.mark.skipif(not DB, reason="no database reachable")
def test_ingest_awards_idempotent_and_gated(tmp_path, monkeypatch):
    from app.config import settings
    from app.models import TenderAward
    from app.tenders.awards import ingest_awards
    from app.tenders.store import ingest

    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    xml = (FIXTURES / "kerndaten_award.xml").read_text(encoding="utf-8")
    record = {
        "source": "kerndaten", "source_notice_id": "t2test-award-1",
        "notice_type": "result",
        "title": "Rahmenvertrag Absperrschieber",     # relevant on purpose
        "buyer_name": "Stadtwerke Test", "buyer_country": "AT",
        "cpv_codes": ["42131260"], "contract_nature": "supplies",
        "raw_payload": xml, "raw_suffix": "xml",
    }
    session = SessionLocal()
    try:
        notice, _ = ingest(session, record)
        assert notice.relevant
        assert ingest_awards(session, notice, record) == 1
        assert ingest_awards(session, notice, record) == 0   # idempotent
        award = session.query(TenderAward).filter_by(
            notice_id=notice.id).one()
        assert award.winner_key.startswith("wifo")
        assert award.buyer_name == "Stadtwerke Test"
        # the persisted three-tier wiring: this record has duration but
        # NO start/end -> no computed date, basis stays empty
        assert award.contract_end is None
        assert award.expiry_basis is None
        assert award.duration_months == 24

        # competitions and irrelevant results never get award rows
        competition = dict(record, source_notice_id="t2test-award-2",
                           notice_type="competition")
        notice2, _ = ingest(session, competition)
        assert ingest_awards(session, notice2, competition) == 0
        irrelevant = dict(record, source_notice_id="t2test-award-3",
                          title="Löschfahrzeug", cpv_codes=["42122110"])
        notice3, _ = ingest(session, irrelevant)
        assert not notice3.relevant
        assert ingest_awards(session, notice3, irrelevant) == 0
    finally:
        session.rollback()
        session.execute(text(
            "delete from tender_award where notice_id in (select id from "
            "tender_notice where source_notice_id like 't2test-%')"))
        session.execute(text(
            "delete from tender_notice "
            "where source_notice_id like 't2test-%'"))
        session.commit()
        session.close()


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_framework_report_sections(tmp_path, monkeypatch):
    from app.config import settings
    from app.models import TenderAward
    from app.tenders.frameworks import framework_report, report_lines, report_pdf
    from app.tenders.store import ingest

    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    today = datetime(2026, 8, 1, tzinfo=timezone.utc)
    session = SessionLocal()
    try:
        notice, _ = ingest(session, {
            "source": "ted", "source_notice_id": "t2test-report-1",
            "notice_type": "result", "title": "RV Schieber",
            "buyer_name": "BWB", "cpv_codes": ["42131260"],
            "contract_nature": "supplies", "raw_payload": "{}",
        })

        def add(**kw):
            session.add(TenderAward(notice_id=notice.id, source="ted",
                                    buyer_name="BWB", title="RV Schieber",
                                    **kw))
        add(winner_name="Düker", winner_key="dueker", framework=True,
            contract_end=datetime(2027, 3, 1, tzinfo=timezone.utc),
            expiry_basis="explizit")
        add(winner_name="Hawle", winner_key="hawle", framework=True,
            award_date=datetime(2022, 5, 1, tzinfo=timezone.utc))  # watch
        add(winner_name="NoFrame", winner_key="noframe", framework=False,
            award_date=datetime(2021, 5, 1, tzinfo=timezone.utc))  # excluded
        session.flush()
        # kerndaten-style unknown framework: watch ONLY when the title
        # itself names a framework
        session.add(TenderAward(
            notice_id=notice.id, source="kerndaten", buyer_name="BWB",
            title="Rahmenvertrag Ersatzteile", winner_name="RahmenAT",
            winner_key="rahmenat", framework=None,
            award_date=datetime(2022, 5, 1, tzinfo=timezone.utc)))
        session.add(TenderAward(
            notice_id=notice.id, source="kerndaten", buyer_name="BWB",
            title="Einmalige Lieferung", winner_name="EinmalAT",
            winner_key="einmalat", framework=None,
            award_date=datetime(2022, 5, 1, tzinfo=timezone.utc)))
        session.flush()

        report = framework_report(session, today=today)
        ends = [e["winner"] for e in report["laufzeitende"]
                if e["buyer"] == "BWB"]
        watch = [e["winner"] for e in report["watch"]
                 if e["buyer"] == "BWB"]
        assert "Düker" in ends
        assert "Hawle" in watch
        assert "NoFrame" not in watch       # framework=False never watched
        assert "RahmenAT" in watch          # unknown, but title says Rahmen
        assert "EinmalAT" not in watch      # unknown + no framework signal

        lines = "\n".join(report_lines(report))
        assert "Watch-Liste" in lines and "2027-03-01" in lines
        pdf_path = tmp_path / "report.pdf"
        report_pdf(report, str(pdf_path))
        assert pdf_path.stat().st_size > 1000
    finally:
        session.rollback()
        session.execute(text(
            "delete from tender_award where notice_id in (select id from "
            "tender_notice where source_notice_id like 't2test-%')"))
        session.execute(text(
            "delete from tender_notice "
            "where source_notice_id like 't2test-%'"))
        session.commit()
        session.close()


# ------------------------------------------- eForms awards (AT from 10/2026)

def _eforms(name):
    return (FIXTURES / name).read_bytes().decode("utf-8-sig")


def test_eforms_award_resolves_winner_value_and_real_dates():
    """Real notice (TED 85105-2025, MA 31 Wien, Schieber DN25-60) with two
    placeholders measured in the wild: NoticeResult/TotalAmount = 1 EUR
    and TenderResult/AwardDate = 2000-01-01. The winner comes through the
    reference chain, never the contact person's <Name> under Company."""
    from decimal import Decimal

    (row,) = awards._from_eforms(_eforms("eforms_can_ted_85105_2025.xml"))
    assert row["winner_name"] == "E.Hawle Armaturenwerke GmbH"
    assert "Mustermann" not in row["winner_name"]
    assert row["value"] == Decimal("1725949.14")      # the winning tender
    assert row["currency"] == "EUR"
    assert row["award_date"].date().isoformat() == "2025-01-27"  # BT-145
    assert row["contract_end"].date().isoformat() == "2027-12-31"
    assert row["framework"] is False
    assert row["lot_id"] == "LOT-7513"


def test_eforms_award_start_plus_duration_is_the_computed_tier():
    """TED 66222-2025: StartDate + DurationMeasure 4 YEAR, no EndDate,
    framework — the 'berechnet' expiry tier."""
    (row,) = awards._from_eforms(_eforms("eforms_can_ted_66222_2025.xml"))
    assert row["winner_name"] == "Alpe Pipe Systems GmbH & CO KG"
    assert row["contract_end"] is None
    assert row["contract_start"].date().isoformat() == "2024-08-01"
    assert row["duration_months"] == 48
    assert row["framework"] is True


def test_at_eforms_records_route_to_the_eforms_extractor():
    rows = awards.extract_awards({
        "source": "at_eforms",
        "raw_payload": _eforms("eforms_can_ted_85105_2025.xml")})
    assert rows and rows[0]["winner_name"] == "E.Hawle Armaturenwerke GmbH"


def test_placeholder_amounts_are_unknown_not_one_euro():
    """eForms makes the result value mandatory; buyers who will not
    disclose it enter 1. Stored as-is it read as a one-euro contract."""
    from decimal import Decimal
    assert awards._money("1") is None
    assert awards._money("0.01") is None
    assert awards._money(["1"]) is None
    assert awards._money("1725949.14") == Decimal("1725949.14")
    assert awards._money(["842545.20"]) == Decimal("842545.20")


def test_ted_award_date_falls_back_to_contract_conclusion():
    """winner-decision-date is often absent; without the BT-145
    fallback the award had no date and dropped off the watch list."""
    (row,) = awards._from_ted({
        "winner-name": {"deu": ["E.Hawle Armaturenwerke GmbH"]},
        "result-value-notice": "1",
        "contract-conclusion-date": ["2025-01-27+01:00"]})
    assert row["award_date"].date().isoformat() == "2025-01-27"
    assert row["value"] is None                  # the 1-EUR placeholder


def test_eforms_award_records_the_renewal_option_next_to_the_base_end():
    """Six of eight real MA 31 award notices end 2027-12-31 but may be
    renewed up to three times, to 2030 — the watch list, which exists to
    time re-tenders, showed a definitive 2027. The base end stays what
    the notice says; the option rides next to it, never folded into an
    invented later date."""
    (row,) = awards._from_eforms(_eforms("eforms_can_ted_66222_2025.xml"))
    assert row["renewal_note"] == "Verlängerungsoption: max. 3×"
    assert row["contract_end"] is None          # nothing invented

    (row,) = awards._from_eforms(_eforms("eforms_can_ted_85105_2025.xml"))
    assert row["contract_end"].date().isoformat() == "2027-12-31"
    # the buyer's own text contradicts its end date — shown verbatim so a
    # human sees the conflict instead of a silent pick
    assert "31.12.2026" in row["renewal_note"]


def test_frameworks_report_shows_the_renewal_option():
    from datetime import datetime, timezone
    from types import SimpleNamespace

    from app.tenders.frameworks import _entry

    award = SimpleNamespace(
        buyer_name="MA 31", title="Hydranten", winner_name="Gratz & Böhm",
        value=None, currency=None, award_date=None, framework=False,
        contract_end=datetime(2027, 12, 31, tzinfo=timezone.utc),
        expiry_basis="explizit", source="at_eforms",
        renewal_note="Verlängerungsoption: max. 3× — bis max. 31.12.2030")
    entry = _entry(award, datetime(2026, 9, 24, tzinfo=timezone.utc))
    assert entry["renewal_note"].startswith("Verlängerungsoption")
