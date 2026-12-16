"""KPI guarantees: every metric has a written definition, the numbers
compute from the audit trail alone, periods are Vienna calendar months,
and snapshots persist. The metric tests run on CONSTRUCTED trails
(app.kpi.compute is pure) — each pins one definition; the DB-backed
tests pin the loader, the baseline audit, the snapshots and the API."""

import re
import uuid
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from app.kpi import (
    DEFINITIONS,
    LABELS,
    PROVISIONAL,
    PROVISIONAL_NOTE,
    Baseline,
    ClarDraft,
    Corr,
    Ev,
    Line,
    Outbound,
    QuoteVersion,
    Trail,
    all_time,
    compute,
    compute_kpis,
    month_key,
    month_period,
    parse_period,
    shift_month,
    take_snapshot,
)

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

needs_db = pytest.mark.skipif(not DB, reason="no database reachable")

UTC = timezone.utc
MARCH = month_period("2026-03")
APRIL = month_period("2026-04")
NOW = datetime(2026, 4, 20, 12, tzinfo=UTC)


def at(day, hour=9, month=3):
    return datetime(2026, month, day, hour, tzinfo=UTC)


def walk(iid, states, start, step_hours=1, actor="worker:t", details=None):
    """Genesis + one transition per state, step_hours apart."""
    details = details or {}
    events = [Ev(iid, None, "received", "worker:intake", start)]
    prev, when = "received", start
    for state in states:
        when = when + timedelta(hours=step_hours)
        events.append(Ev(iid, prev, state, actor, when,
                         details.get(state)))
        prev = state
    return events


def ids(n):
    return [uuid.uuid4() for _ in range(n)]


# ------------------------------------------------------------ contract

def test_every_metric_and_detail_has_a_definition_and_label():
    data = compute(Trail(), MARCH, now=NOW)
    keys = set(data["metrics"]) | set(data["details"])
    assert keys == set(DEFINITIONS)
    assert set(LABELS) >= keys
    for definition in DEFINITIONS.values():
        assert len(definition) > 20            # a real sentence, not a label
    for key in PROVISIONAL:
        assert PROVISIONAL_NOTE in DEFINITIONS[key]
    assert data["provisional"] == list(PROVISIONAL)


def test_empty_trail_reads_no_data_not_zero_percent():
    metrics = compute(Trail(), MARCH, now=NOW)["metrics"]
    for key, value in metrics.items():
        if key.endswith(("_pct", "_median")):
            assert value is None, key


def test_month_periods_are_vienna_calendar_months():
    # CET in March until the 29th, CEST after: April 1 00:00 local is
    # 22:00 UTC on March 31
    assert MARCH.start == datetime(2026, 2, 28, 23, tzinfo=UTC)
    assert MARCH.end == datetime(2026, 3, 31, 22, tzinfo=UTC)
    assert MARCH.contains(datetime(2026, 2, 28, 23, 30, tzinfo=UTC))
    assert not MARCH.contains(datetime(2026, 3, 31, 22, 30, tzinfo=UTC))
    assert MARCH.label == "März 2026"
    assert month_key(datetime(2026, 3, 31, 22, 30, tzinfo=UTC)) == "2026-04"
    assert shift_month("2026-01", -1) == "2025-12"
    assert parse_period(None).key == parse_period("all").key == "all"
    assert parse_period("2026-9").key == "2026-09"
    for bad in ("2026-13", "März", "2026-09-01", "1850-01"):
        with pytest.raises(ValueError):
            parse_period(bad)


# ------------------------------------------------------ volume metrics

def test_inquiries_received_and_drafts_created_by_period():
    a, b, c = ids(3)
    trail = Trail(
        events=(walk(a, ["parsing", "extracting", "gap_check", "matching",
                         "pricing", "in_review"], at(2))
                + walk(b, ["parsing", "extracting", "gap_check"], at(30))
                + walk(c, ["parsing"], at(2, month=4))),
        clarifications=[ClarDraft(b, at(30, 14))])
    march = compute(trail, MARCH, now=NOW)
    assert march["metrics"]["inquiries_received"] == 2
    assert march["metrics"]["drafts_created"] == 2
    assert march["details"]["drafts"] == {"angebotsentwuerfe": 1,
                                          "rueckfrageentwuerfe": 1}
    assert compute(trail, APRIL, now=NOW)["metrics"][
        "inquiries_received"] == 1
    assert compute(trail, all_time(), now=NOW)["metrics"][
        "inquiries_received"] == 3


# ------------------------------------------------------- acceptance KPI

def test_acceptance_counts_drafts_reached_without_prior_correction():
    ok_review, ok_clar, touched, running, rejected = ids(5)
    path = ["parsing", "extracting", "gap_check", "matching", "pricing",
            "in_review"]
    trail = Trail(
        events=(walk(ok_review, path, at(2))
                + walk(ok_clar, ["parsing", "extracting", "gap_check"],
                       at(3))
                + walk(touched, path, at(4))
                + walk(running, ["parsing", "extracting"], at(5))
                + walk(rejected, ["rejected"], at(6))),
        clarifications=[ClarDraft(ok_clar, at(3, 14))],
        corrections=[
            # AFTER the draft: the normal review — does not count
            Corr(ok_review, "position", uuid.uuid4(), "dn", at(3)),
            # BEFORE the first draft: manual data entry
            Corr(touched, "position", uuid.uuid4(), "pn", at(4, 10)),
        ],
        statuses={ok_review: "in_review", ok_clar: "gap_check",
                  touched: "in_review", running: "extracting",
                  rejected: "rejected"})
    data = compute(trail, MARCH, now=NOW)
    assert data["metrics"]["acceptance_no_touch_pct"] == 40.0   # 2 of 5
    assert data["details"]["acceptance"] == {
        "kohorte": 5, "entwurf_erreicht": 3, "ohne_eingriff": 2,
        "eingriff_vor_entwurf": 1, "noch_in_bearbeitung": 1,
        "nicht_erreicht": 2}
    assert data["targets"]["acceptance_no_touch_pct"] == {"op": ">=",
                                                         "value": 70}


# --------------------------------------------------- time-to-quote KPI

SEND_PATH = ["parsing", "extracting", "gap_check", "matching", "pricing",
             "in_review", "approved", "sent"]


def _sent(iid, start, hours_to_send, quote_version=1, outbound=None):
    step = hours_to_send / len(SEND_PATH)
    detail = {"quote_version": quote_version}
    if outbound:
        detail["outbound_message_id"] = outbound
    return walk(iid, SEND_PATH, start, step, details={"sent": detail})


def test_time_to_quote_median_by_send_month_and_baseline_halved():
    a, b, late = ids(3)
    trail = Trail(events=(_sent(a, at(27, month=2), 10)   # sent in March?
                          + _sent(b, at(5), 30)
                          + _sent(late, at(10, month=4), 5)))
    # a: genesis Feb 27 09:00, sent 10 h later — still February
    march = compute(trail, MARCH, now=NOW)["metrics"]
    assert march["time_to_quote_hours_median"] == 30.0
    assert march["quotes_sent"] == 1
    assert march["time_to_quote_vs_baseline_pct"] is None   # no baseline

    trail.events += _sent(uuid.uuid4(), at(6), 10)
    trail.baseline = Baseline(Decimal("48"), date(2026, 1, 15),
                              "chef@example.com", at(1))
    data = compute(trail, MARCH, now=NOW)
    assert data["metrics"]["time_to_quote_hours_median"] == 20.0
    assert data["metrics"]["time_to_quote_vs_baseline_pct"] == 41.7
    base = data["details"]["time_to_quote_baseline"]
    assert base["halbiert"] is True and base["value_hours"] == 48.0
    assert base["actor"] == "chef@example.com" and base["n"] == 2

    trail.baseline = Baseline(Decimal("30"), date(2026, 1, 15), "x", at(1))
    base = compute(trail, MARCH, now=NOW)["details"]["time_to_quote_baseline"]
    assert base["halbiert"] is False


# --------------------------------------------------- outcomes and value

def test_win_rate_counts_by_outcome_month_and_values_stay_exact():
    a, b, c = ids(3)
    trail = Trail(
        events=(_sent(a, at(2), 5) + [Ev(a, "sent", "won", "chef", at(10))]
                + _sent(b, at(3), 5) + [Ev(b, "sent", "lost", "chef", at(11))]
                + _sent(c, at(4), 5)
                + [Ev(c, "sent", "won", "chef", at(2, month=4))]),
        quotes=[QuoteVersion(a, 1, Decimal("1000.10")),
                QuoteVersion(b, 1, Decimal("999.99")),
                QuoteVersion(b, 2, Decimal("2000.20")),   # latest counts
                QuoteVersion(c, 1, Decimal("0.01"))],
        statuses={a: "won", b: "lost", c: "won"})
    march = compute(trail, MARCH, now=NOW)["metrics"]
    assert march["win_rate_pct"] == 50.0
    assert march["sent_value_eur"] == 3000.31
    assert march["won_value_eur"] == 1000.10
    assert compute(trail, all_time(), now=NOW)["metrics"][
        "win_rate_pct"] == 66.7
    trend = compute(trail, APRIL, now=NOW)["details"]["win_rate_trend"]
    assert len(trend) == 12 and trend[-1]["monat"] == "2026-04"
    assert trend[-1]["gewonnen"] == 1 and trend[-2]["quote_pct"] == 50.0


def test_same_state_evidence_events_never_count_as_reaching_a_state():
    iid = uuid.uuid4()
    trail = Trail(events=walk(iid, ["parsing"], at(2)) + [
        Ev(iid, "sent", "sent", "worker:intake", at(3),
           {"unhandled_reply": True})])
    metrics = compute(trail, MARCH, now=NOW)["metrics"]
    assert metrics["quotes_sent"] == 0


# ------------------------------------------------ follow-up coverage KPI

def test_followup_coverage_touch_or_early_outcome_above_threshold():
    touch, early, missed, small, not_due, exact = ids(6)
    events, quotes, outbound = [], [], []
    for iid, start, total in ((touch, at(2), "3000"), (early, at(3), "2500"),
                              (missed, at(4), "5000"), (small, at(5), "1500"),
                              (not_due, at(30), "2001"),
                              (exact, at(6), "2000")):
        mail = f"<q-{iid}>"
        events += _sent(iid, start, 1, outbound=mail)
        quotes.append(QuoteVersion(iid, 1, Decimal(total)))
        outbound.append(Outbound(iid, mail, "kunde@x.example",
                                 start + timedelta(hours=1)))
    # touch: a customer nudge on day 6
    outbound.append(Outbound(touch, "<f1>", "kunde@x.example", at(8)))
    # missed: only an INTERNAL reminder and a clarification mail
    outbound.append(Outbound(missed, "<i1>", "vertrieb@wir.example", at(7)))
    outbound.append(Outbound(missed, "<c1>", "kunde@x.example", at(7),
                             clarification=True))
    events.append(Ev(early, "sent", "won", "chef", at(5)))     # before D5
    events.append(Ev(missed, "sent", "lost", "chef", at(20)))  # after due
    trail = Trail(events=events, quotes=quotes, outbound=outbound)

    data = compute(trail, MARCH, now=at(1, month=4))
    assert data["metrics"]["followup_coverage_pct"] == 66.7
    detail = data["details"]["followup_coverage"]
    assert detail["faellig"] == 3 and detail["abgedeckt"] == 2
    assert detail["per_kunden_mail"] == 1 and detail["per_ergebnis"] == 1
    assert detail["noch_nicht_faellig"] == 1
    assert detail["offen"] == [str(missed)]
    assert detail["schwelle_eur"] == 2000.0
    assert detail["erster_kundenkontakt_tag"] == 5
    assert detail["erster_kundenkontakt_quelle"] == "Kadenz"


def test_followup_coverage_not_yet_due_never_counts_even_when_covered():
    """Review find: a quote not yet due entered numerator AND denominator
    as soon as it had a touch or an outcome, while an uncovered one did
    not — the one-sided inclusion inflated the rate the monthly snapshot
    freezes (0 % per the definition, 50 % computed)."""
    from zoneinfo import ZoneInfo

    from app.workers.kpi import next_monthly_run
    open_one, won_early, touched_early = ids(3)
    events, quotes, outbound = [], [], []
    for iid, start in ((open_one, at(2)), (won_early, at(30)),
                       (touched_early, at(30, hour=10))):
        mail = f"<q-{iid}>"
        events += _sent(iid, start, 1, outbound=mail)
        quotes.append(QuoteVersion(iid, 1, Decimal("5000")))
        outbound.append(Outbound(iid, mail, "kunde@x.example",
                                 start + timedelta(hours=1)))
    events.append(Ev(won_early, "sent", "won", "chef", at(31)))
    outbound.append(Outbound(touched_early, "<f>", "kunde@x.example",
                             at(31)))
    trail = Trail(events=events, quotes=quotes, outbound=outbound)
    # the monthly chain's run for March: 01.04. 06:00 Vienna
    now = next_monthly_run(datetime(2026, 3, 31, 12, tzinfo=UTC))
    assert now.astimezone(ZoneInfo("Europe/Vienna")).day == 1
    data = compute(trail, MARCH, now=now)
    assert data["metrics"]["followup_coverage_pct"] == 0.0
    detail = data["details"]["followup_coverage"]
    assert detail["faellig"] == 1 and detail["abgedeckt"] == 0
    assert detail["noch_nicht_faellig"] == 2
    assert detail["offen"] == [str(open_one)]
    # once due, the early outcome and the early touch count as covered
    later = compute(trail, MARCH, now=at(10, month=4))
    assert later["metrics"]["followup_coverage_pct"] == 66.7
    assert later["details"]["followup_coverage"]["noch_nicht_faellig"] == 0


def test_first_customer_touch_day_follows_the_follow_up_cadence(monkeypatch):
    """The coverage window closes when the FIRST CUSTOMER touch is due —
    read from the same cadence the scheduler plans with, so the KPI can
    never measure against a day no mail goes out on."""
    from app.config import settings
    from app.followups import first_customer_touch

    monkeypatch.setattr(settings, "kpi_followup_first_customer_touch_day",
                        None)
    # default cadence: D3 internal reminder, D5 first customer touch
    assert first_customer_touch() == (5, "Kadenz")
    monkeypatch.setattr(settings, "followup_cadence_days", "2,4,9")
    monkeypatch.setattr(settings, "followup_cadence_kinds",
                        "reminder,customer,customer")
    assert first_customer_touch() == (4, "Kadenz")
    # an internal-only cadence has no customer day: the documented
    # fallback, named as such
    monkeypatch.setattr(settings, "followup_cadence_kinds",
                        "reminder,escalation,reminder")
    assert first_customer_touch() == (5, "Standard")
    # an explicit KPI setting stays an override
    monkeypatch.setattr(settings, "kpi_followup_first_customer_touch_day", 7)
    assert first_customer_touch() == (7, "Einstellung")


def test_coverage_window_moves_with_the_cadence(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "kpi_followup_first_customer_touch_day",
                        None)
    monkeypatch.setattr(settings, "followup_cadence_days", "3,10,20")
    monkeypatch.setattr(settings, "followup_cadence_kinds",
                        "reminder,customer,escalation")
    iid = uuid.uuid4()
    start = at(1)
    events = _sent(iid, start, 1, outbound="<q>")
    trail = Trail(events=events,
                  quotes=[QuoteVersion(iid, 1, Decimal("5000"))],
                  outbound=[Outbound(iid, "<q>", "kunde@x.example",
                                     start + timedelta(hours=1))])
    # D8: past the old fixed D5, but the first customer touch is D10
    data = compute(trail, MARCH, now=at(9))
    detail = data["details"]["followup_coverage"]
    assert detail["erster_kundenkontakt_tag"] == 10
    assert detail["noch_nicht_faellig"] == 1 and detail["faellig"] == 0


# ------------------------------------------------ accuracy / corrections

def test_touch_rate_and_per_field_accuracy():
    iid = uuid.uuid4()
    p1, p2, p3, p4 = ids(4)
    l3a, l3b = ids(2)
    trail = Trail(
        events=walk(iid, ["parsing", "extracting", "gap_check", "matching",
                          "pricing", "in_review"], at(2)),
        positions={iid: 4},
        quotes=[QuoteVersion(iid, 1, Decimal("10"),
                             (Line(l3a, p3, Decimal("5")),)),
                QuoteVersion(iid, 2, Decimal("10"),
                             (Line(l3b, p3, Decimal("5")),))],
        corrections=[
            Corr(iid, "position", p1, "dn", at(3)),
            Corr(iid, "position", p1, "dn", at(3, 10)),     # same position
            Corr(iid, "match", p2, "article_no", at(3)),
            Corr(iid, "quote_line", l3a, "unit_price", at(3)),
            Corr(iid, "quote_line", l3b, "unit_price", at(3, 11)),
            Corr(iid, "clarification", uuid.uuid4(), "draft_email", at(3)),
        ])
    data = compute(trail, MARCH, now=NOW)
    assert data["metrics"]["touch_rate_pct"] == 50.0      # p1 + p2 of 4
    assert data["metrics"]["corrections_total"] == 6
    report = data["details"]["field_corrections"]
    assert report["positionen"] == 4
    assert report["felder"]["dn"] == {"korrigiert": 1, "bestaetigt": 0,
                                      "quote_pct": 25.0,
                                      "genauigkeit_pct": 75.0,
                                      "art": "erfassung"}
    assert report["felder"]["article_no"]["korrigiert"] == 1
    # two overrides on the SAME position (two quote versions) count once
    assert report["felder"]["unit_price"]["korrigiert"] == 1
    assert report["felder"]["unit_price"]["art"] == "preis"
    assert report["felder"]["pn"]["genauigkeit_pct"] == 100.0
    assert report["texte"] == {"clarification.draft_email": 1}


def test_a_confirmation_is_no_correction():
    """Re-submitting the stored value is how a reviewer CONFIRMS an
    'Unsicher erkannt' reading (old == new in the log). It used to count
    as a correction: the field read 0 % accurate and the position as
    touched, although the extraction had read it right."""
    iid = uuid.uuid4()
    p1, p2 = ids(2)
    trail = Trail(
        events=walk(iid, ["parsing", "extracting", "gap_check", "matching",
                          "pricing", "in_review"], at(2)),
        positions={iid: 2},
        corrections=[
            Corr(iid, "position", p1, "werkstoff", at(3), confirmed=True),
            Corr(iid, "match", p2, "article_no", at(3), confirmed=True),
        ])
    data = compute(trail, MARCH, now=NOW)
    assert data["metrics"]["touch_rate_pct"] == 0.0
    assert data["metrics"]["corrections_total"] == 0
    felder = data["details"]["field_corrections"]["felder"]
    assert felder["werkstoff"]["genauigkeit_pct"] == 100.0
    assert felder["werkstoff"]["korrigiert"] == 0
    assert felder["werkstoff"]["bestaetigt"] == 1
    assert felder["article_no"]["bestaetigt"] == 1
    assert data["details"]["acceptance"]["ohne_eingriff"] == 1

    # a real correction of the same field still counts — once
    trail.corrections.append(Corr(iid, "position", p1, "werkstoff", at(4)))
    felder = compute(trail, MARCH, now=NOW)["details"][
        "field_corrections"]["felder"]
    assert felder["werkstoff"]["korrigiert"] == 1
    assert felder["werkstoff"]["bestaetigt"] == 0


def test_auto_match_and_clarification_rate():
    a, b = ids(2)
    trail = Trail(
        events=(walk(a, ["parsing", "extracting", "gap_check", "matching",
                         "pricing"], at(2),
                     details={"pricing": {"auto_matched": 3,
                                          "open_choice": 1,
                                          "unmatched": 0}})
                + walk(b, ["parsing", "extracting", "gap_check"], at(3))),
        clarifications=[ClarDraft(b, at(3, 15))])
    metrics = compute(trail, MARCH, now=NOW)["metrics"]
    assert metrics["auto_match_rate_pct"] == 75.0
    assert metrics["clarification_rate_pct"] == 50.0


def test_clarification_loop_from_send_to_merged_reply():
    iid = uuid.uuid4()
    events = walk(iid, ["parsing", "extracting", "gap_check"], at(2))
    events += [
        Ev(iid, "gap_check", "awaiting_clarification", "worker:drafting",
           at(3, 8), {"clarification_round": 1}),
        # evidence rows in between must not disturb the pairing
        Ev(iid, "awaiting_clarification", "awaiting_clarification",
           "worker:intake", at(3, 9), {"unhandled_reply": True}),
        Ev(iid, "awaiting_clarification", "extracting", "worker:intake",
           at(3, 18), {"clarification_answered": True}),
        Ev(iid, "extracting", "gap_check", "worker:extraction", at(3, 19)),
        Ev(iid, "gap_check", "awaiting_clarification", "worker:drafting",
           at(4, 8), {"clarification_round": 2}),       # never answered
    ]
    data = compute(Trail(events=events), MARCH, now=NOW)
    assert data["metrics"]["clarification_loop_hours_median"] == 11.0
    assert data["details"]["clarification_loop"] == {"runden": 2,
                                                     "beantwortet": 1}


def test_reviewer_round_counts_from_its_mail_not_its_request():
    """A reviewer round moves in_review -> awaiting_clarification at
    REQUEST time (the mail follows after drafting + approval, or never).
    Counting there reported unsent rounds as 'mit Versand' and started
    the clock before the customer had anything to answer."""
    unsent, answered = ids(2)
    c_unsent, c_answered = ids(2)
    reviewed = ["parsing", "extracting", "gap_check", "matching",
                "pricing", "in_review"]
    events = walk(unsent, reviewed, at(2)) + [
        Ev(unsent, "in_review", "awaiting_clarification", "chef@example.com",
           at(3, 8), {"clarification_round": 1, "reviewer_request": True,
                      "clarification_id": str(c_unsent)}),
        Ev(unsent, "awaiting_clarification", "rejected", "chef@example.com",
           at(5, 8)),
    ]
    events += walk(answered, reviewed, at(2)) + [
        Ev(answered, "in_review", "awaiting_clarification",
           "chef@example.com", at(3, 8),
           {"clarification_round": 1, "reviewer_request": True,
            "clarification_id": str(c_answered)}),
        Ev(answered, "awaiting_clarification", "extracting", "worker:intake",
           at(3, 16), {"clarification_answered": True}),
        Ev(answered, "extracting", "gap_check", "worker:extraction",
           at(3, 17)),
    ]
    trail = Trail(events=events, clar_sent={
        str(c_unsent): None,
        str(c_answered): at(3, 12)})          # mailed 4 h after the request
    data = compute(trail, MARCH, now=NOW)
    assert data["details"]["clarification_loop"] == {"runden": 1,
                                                     "beantwortet": 1}
    assert data["metrics"]["clarification_loop_hours_median"] == 5.0


# ------------------------------------------------------- guardrail KPI

def test_guardrail_catches_and_eur_protected_are_provisional():
    iid = uuid.uuid4()
    p1, p2, p3 = ids(3)
    v1 = QuoteVersion(iid, 1, Decimal("0"), (
        Line(uuid.uuid4(), p1, Decimal("100.00"), ("margin_floor",)),
        Line(uuid.uuid4(), p2, Decimal("200.00"), ("discount_anomaly",)),
        Line(uuid.uuid4(), p3, Decimal("50.00")),
    ))
    v2 = QuoteVersion(iid, 2, Decimal("0"), (
        Line(uuid.uuid4(), p1, Decimal("130.50")),          # raised
        Line(uuid.uuid4(), p2, Decimal("200.00"),
             ("discount_anomaly",)),                        # left as is
        Line(uuid.uuid4(), p3, Decimal("50.00")),
    ))
    v3 = QuoteVersion(iid, 3, Decimal("0"), (               # after sending
        Line(uuid.uuid4(), p3, Decimal("10.00"), ("margin_floor",)),))
    trail = Trail(events=_sent(iid, at(2), 5, quote_version=2),
                  quotes=[v1, v2, v3])
    data = compute(trail, MARCH, now=NOW)
    assert data["metrics"]["guardrail_alerts"] == 2
    assert data["metrics"]["guardrail_catches"] == 1
    assert data["metrics"]["eur_protected"] == 30.50
    assert {"guardrail_catches", "eur_protected"} <= set(
        data["provisional"])


def test_a_discount_history_alarm_is_a_price_alarm():
    """Pricing's customer-history alert is re-judged as a PRICE alert by
    quoting; the KPI hard-coded only the two guards, so a line the
    reviewer re-priced after a Rabatt-Historie deviation was missing from
    every guardrail number. The two lists are one list now."""
    from app.kpi import GUARD_ALERTS
    from app.quoting import PRICE_ALERT_KINDS
    assert set(GUARD_ALERTS) == set(PRICE_ALERT_KINDS)
    assert "discount_history" in GUARD_ALERTS
    iid, p1 = uuid.uuid4(), uuid.uuid4()
    v1 = QuoteVersion(iid, 1, Decimal("0"), (
        Line(uuid.uuid4(), p1, Decimal("88.00"), ("discount_history",)),))
    v2 = QuoteVersion(iid, 2, Decimal("0"), (
        Line(uuid.uuid4(), p1, Decimal("92.00")),))          # re-priced
    trail = Trail(events=_sent(iid, at(2), 5, quote_version=2),
                  quotes=[v1, v2])
    metrics = compute(trail, MARCH, now=NOW)["metrics"]
    assert metrics["guardrail_alerts"] == 1
    assert metrics["guardrail_catches"] == 1
    assert metrics["eur_protected"] == 4.0


# ---------------------------------------------- reply-proposal accuracy

def test_reply_proposal_agreement_against_human_outcomes():
    agree, disagree, unclear, open_ = ids(4)
    events = []
    for iid, proposal, outcome in ((agree, "won", "won"),
                                   (disagree, "lost", "won"),
                                   (unclear, "unklar", "lost"),
                                   (open_, "won", None)):
        events += _sent(iid, at(2), 5)
        events.append(Ev(iid, "sent", "sent", "worker:classify", at(5),
                         {"reply_classification": {"proposal": proposal}}))
        if outcome:
            events.append(Ev(iid, "sent", outcome, "chef", at(6)))
    data = compute(Trail(events=events), MARCH, now=NOW)
    assert data["metrics"]["reply_proposal_agreement_pct"] == 50.0
    detail = data["details"]["reply_proposals"]
    assert detail["won"] == 2 and detail["lost"] == 1
    assert detail["unklar"] == 1
    assert detail["entschieden"] == 2 and detail["bestaetigt"] == 1


def test_available_periods_run_from_first_inquiry_to_now():
    trail = Trail(events=walk(uuid.uuid4(), [], at(15, month=1)))
    periods = compute(trail, all_time(), now=NOW)["available_periods"]
    assert periods == ["2026-04", "2026-03", "2026-02", "2026-01"]


# ------------------------------------------------------------ PDF page

def _busy_trail():
    events, quotes, corrections = [], [], []
    for n in range(40):
        iid = uuid.uuid4()
        start = at(1 + n % 27, month=1 + n % 4)
        events += _sent(iid, start, 5 + n, outbound=f"<q{n}>")
        events.append(Ev(iid, "sent", "won" if n % 3 else "lost", "chef",
                         start + timedelta(days=2)))
        quotes.append(QuoteVersion(iid, 1, Decimal("2500.00") + n, (
            Line(uuid.uuid4(), uuid.uuid4(), Decimal("100"),
                 ("margin_floor",)),)))
        corrections.append(Corr(iid, "position", uuid.uuid4(), "dn",
                                start + timedelta(hours=3)))
    return Trail(events=events, quotes=quotes, corrections=corrections,
                 positions={q.inquiry_id: 3 for q in quotes},
                 statuses={q.inquiry_id: "won" for q in quotes},
                 baseline=Baseline(
                     Decimal("72"), date(2026, 1, 10),
                     "vertriebsleitung@example.com", at(1)))


def test_monthly_pdf_is_one_page_with_definitions():
    from app.kpi_report import _render, build_kpi_report

    trail = _busy_trail()
    month = compute(trail, MARCH, now=NOW)
    overall = compute(trail, all_time(), now=NOW)
    pdf = build_kpi_report(month, overall)
    assert pdf.startswith(b"%PDF")
    pages = len(re.findall(rb"/Type\s*/Page(?!s)", pdf))
    assert pages == 1
    assert _render(month, overall, 6.5)[1] == 1   # fits without shrinking


def test_monthly_pdf_shows_every_corrected_field_incl_temperatur():
    """Review find: the PDF's per-field row came from a fixed list without
    temperatur, while the touch rate on the same page counted its
    corrections. Every field the details report is a column now."""
    import io

    import pdfplumber

    from app.kpi_report import build_kpi_report, field_keys

    trail = _busy_trail()
    trail.corrections[:] = [
        Corr(c.inquiry_id, c.entity, c.record_id,
             "temperatur" if (n // 4) % 2 == 0 else c.field, c.at)
        for n, c in enumerate(trail.corrections)]
    # a spec field outside REPORTED_FIELDS gets its column too
    first = trail.corrections[0]
    trail.corrections.append(Corr(first.inquiry_id, "position",
                                  uuid.uuid4(), "nennlaenge", first.at))
    month = compute(trail, MARCH, now=NOW)
    overall = compute(trail, all_time(), now=NOW)
    assert month["details"]["field_corrections"]["felder"][
        "temperatur"]["korrigiert"] > 0
    keys = field_keys(month, overall)
    assert "temperatur" in keys and keys[-1] == "nennlaenge"
    pdf = build_kpi_report(month, overall)
    assert len(re.findall(rb"/Type\s*/Page(?!s)", pdf)) == 1
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        page = document.pages[0]
        words = page.extract_words()
        text = page.extract_text()
    assert "Temperatur" in text and "nennlaenge" in text
    # the widened row still fits between the margins
    assert max(w["x1"] for w in words) <= page.width - 15 * 72 / 25.4 + 0.5
    temperatur = month["details"]["field_corrections"]["felder"][
        "temperatur"]["genauigkeit_pct"]
    assert temperatur < 100.0
    assert f"{temperatur:.1f}".replace(".", ",") + " %" in text


# ------------------------------------------------------ monthly chain

def test_next_monthly_run_is_the_first_at_six_vienna():
    from app.workers.kpi import next_monthly_run

    assert next_monthly_run(datetime(2026, 9, 25, 10, tzinfo=UTC)) == \
        datetime(2026, 10, 1, 4, tzinfo=UTC)          # 06:00 CEST
    assert next_monthly_run(datetime(2026, 12, 3, tzinfo=UTC)) == \
        datetime(2027, 1, 1, 5, tzinfo=UTC)           # 06:00 CET
    assert next_monthly_run(datetime(2026, 10, 1, 3, tzinfo=UTC)) == \
        datetime(2026, 10, 1, 4, tzinfo=UTC)          # later the same day


def test_monthly_job_rearms_even_when_the_month_fails(monkeypatch):
    import app.kpi_report as report_mod
    import app.workers.kpi as kpi_worker

    armed = []
    monkeypatch.setattr(kpi_worker, "arm_kpi_monthly_chain",
                        lambda *a, **k: armed.append(1))

    def boom(*a, **k):
        raise RuntimeError("bad month")

    monkeypatch.setattr(report_mod, "take_monthly_snapshot", boom)
    with pytest.raises(RuntimeError):
        kpi_worker.kpi_monthly_job("2026-03")
    assert armed == [1]


def test_arming_is_guarded_against_duplicate_chains(monkeypatch):
    import app.workers.kpi as kpi_worker
    import app.workers.queue as q

    scheduled = []
    monkeypatch.setattr(q, "enqueue_at",
                        lambda *a, **k: scheduled.append(a) or "job")
    monkeypatch.setattr(q, "chain_already_armed",
                        lambda name, queue="followup": True)
    assert kpi_worker.arm_kpi_monthly_chain() is None and scheduled == []
    monkeypatch.setattr(q, "chain_already_armed",
                        lambda name, queue="followup": False)
    assert kpi_worker.arm_kpi_monthly_chain(
        datetime(2026, 9, 25, tzinfo=UTC)) == "job"
    (stage, when, func), = scheduled
    assert stage == "followup" and func is kpi_worker.kpi_monthly_job
    assert when == datetime(2026, 10, 1, 4, tzinfo=UTC)


# ============================================================ DB-backed

@pytest.fixture()
def session():
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


@needs_db
def test_metrics_compute_from_accumulated_history(session):
    """Metrics come out populated and sane from the REAL loader. The
    history is built here rather than borrowed from the DB's ambient
    rows (an assertion that depended on test ordering tested nothing)."""
    from app.state_machine import S, create_inquiry, transition

    inquiry = create_inquiry(session, actor="worker:t",
                             sender_email=f"m@{uuid.uuid4().hex[:6]}.example")
    for to, actor in ((S.PARSING, "worker:t"), (S.EXTRACTING, "worker:t"),
                      (S.GAP_CHECK, "worker:t"), (S.MATCHING, "worker:t"),
                      (S.PRICING, "worker:t"), (S.IN_REVIEW, "worker:t"),
                      (S.APPROVED, "chef@example.com"),
                      (S.SENT, "worker:mailer")):
        transition(session, inquiry, to, actor=actor)
    session.flush()

    for period in (None, month_key(datetime.now(UTC))):
        data = compute_kpis(session, period)
        metrics = data["metrics"]
        assert metrics["quotes_sent"] >= 1
        assert metrics["inquiries_received"] >= 1
        ttq = metrics["time_to_quote_hours_median"]
        assert ttq is None or ttq >= 0
        for key, value in metrics.items():
            if key.endswith("_pct") and key != \
                    "time_to_quote_vs_baseline_pct":
                assert value is None or 0 <= value <= 100, key
    assert data["period"]["key"] == month_key(datetime.now(UTC))


@needs_db
def test_snapshot_persists(session):
    snapshot = take_snapshot(session)
    session.commit()
    assert snapshot.id is not None and snapshot.kind == "cumulative"
    assert snapshot.metrics["quotes_sent"] >= 0
    assert snapshot.period_end >= snapshot.period_start


@needs_db
def test_touch_rate_counts_match_corrections(session):
    """A reviewer who fixes a wrongly matched article HAS corrected that
    position. Counting only entity='position' left those touches out and
    flattered the one metric meant to be the honest accuracy indicator."""
    from app.models import Correction, Position
    from app.state_machine import S, create_inquiry, transition

    inq = create_inquiry(session, actor="worker:t",
                         sender_email=f"k@{uuid.uuid4().hex[:6]}.example")
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING,
               S.PRICING, S.IN_REVIEW):
        transition(session, inq, to, actor="worker:t")
    position = Position(inquiry_id=inq.id, line_no=1, quantity=1, unit="Stk",
                        product_family="kugelhahn", specs={}, confidence={})
    session.add(position)
    session.flush()

    before = compute_kpis(session)["metrics"]["touch_rate_pct"]
    session.add(Correction(
        inquiry_id=inq.id, entity="match", record_id=position.id,
        field="article_no", old_value="A", new_value="B",
        actor="chef@example.com", stage="in_review"))
    session.flush()
    after = compute_kpis(session)["metrics"]["touch_rate_pct"]

    assert after > (before or 0)
    session.rollback()


@needs_db
def test_confirming_an_uncertain_reading_keeps_the_field_accurate(session):
    """The real path: edit_spec with the stored value (the reviewer's
    'Unsicher erkannt' confirmation) writes a correction row with old ==
    new. Through the real loader it is reported as bestätigt and leaves
    korrigiert, the touch rate and the correction total alone."""
    from app.models import Position
    from app.review import edit_spec
    from app.state_machine import S, create_inquiry, transition

    inq = create_inquiry(session, actor="worker:t",
                         sender_email=f"c@{uuid.uuid4().hex[:6]}.example")
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING,
               S.PRICING, S.IN_REVIEW):
        transition(session, inq, to, actor="worker:t")
    position = Position(
        inquiry_id=inq.id, line_no=1, quantity=2, unit="Stk",
        product_family="absperrklappe",
        specs={"dn": 65, "pn": 16, "werkstoff": "GGG40",
               "anschluss": "wafer"},
        confidence={"werkstoff": 0.7}, uncertain={"werkstoff": 0.7})
    session.add(position)
    session.flush()

    def snapshot():
        data = compute_kpis(session)
        return (data["metrics"]["touch_rate_pct"],
                data["metrics"]["corrections_total"],
                data["details"]["field_corrections"]["felder"]["werkstoff"])

    touch, total, werkstoff = snapshot()
    edit_spec(session, position.id, "werkstoff", "GGG40", "chef@example.com")
    session.flush()
    touch_after, total_after, werkstoff_after = snapshot()
    assert touch_after == touch and total_after == total
    assert werkstoff_after["korrigiert"] == werkstoff["korrigiert"]
    assert werkstoff_after["genauigkeit_pct"] == werkstoff["genauigkeit_pct"]
    assert werkstoff_after["bestaetigt"] == werkstoff["bestaetigt"] + 1
    session.rollback()


@needs_db
def test_kpis_survive_the_dsgvo_scrub(session):
    """The redaction job blanks old_value AND new_value; the KPIs told a
    confirmation from a correction by comparing them, so after a purge
    None == None turned every correction into a confirmation: touch rate
    and correction total fell, field accuracy rose, retroactively. The
    fact is recorded at write time now (and stamped by the scrub on rows
    written before the column) — an Art.-17 purge leaves every KPI as it
    was. A row scrubbed before the fact existed counts as a correction:
    unknown never inflates accuracy."""
    from app.models import Correction, Position
    from app.redaction import purge_inquiry
    from app.review import record_correction
    from app.state_machine import S, create_inquiry, transition

    inq = create_inquiry(session, actor="worker:t",
                         sender_email=f"p@{uuid.uuid4().hex[:6]}.example")
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING,
               S.PRICING, S.IN_REVIEW):
        transition(session, inq, to, actor="worker:t")
    position = Position(
        inquiry_id=inq.id, line_no=1, quantity=2, unit="Stk",
        product_family="absperrklappe",
        specs={"dn": 80, "pn": 25, "werkstoff": "GGG40",
               "anschluss": "wafer"}, confidence={})
    session.add(position)
    session.flush()

    def snapshot():
        data = compute_kpis(session)
        return (data["metrics"], data["details"]["field_corrections"],
                data["details"]["acceptance"])

    base = snapshot()
    record_correction(session, inq.id, "position", position.id, "pn",
                      16, 25, "chef@example.com", "in_review")
    record_correction(session, inq.id, "position", position.id,
                      "werkstoff", "GGG40", "GGG40", "chef@example.com",
                      "in_review")
    # written before correction.confirmed existed: the fact lives only
    # in the values, which the scrub is about to blank
    for field_name, old, new in (("dn", "65", "80"),
                                 ("anschluss", "wafer", "wafer")):
        session.add(Correction(
            inquiry_id=inq.id, entity="position", record_id=position.id,
            field=field_name, old_value=old, new_value=new,
            actor="chef@example.com", stage="in_review", confirmed=None))
    session.flush()
    before = snapshot()
    assert before[0]["corrections_total"] == \
        base[0]["corrections_total"] + 2
    assert before[1]["felder"]["pn"]["korrigiert"] == \
        base[1]["felder"]["pn"]["korrigiert"] + 1
    assert before[1]["felder"]["werkstoff"]["bestaetigt"] == \
        base[1]["felder"]["werkstoff"]["bestaetigt"] + 1

    purge_inquiry(session, inq.id)
    session.flush()
    rows = session.execute(select(Correction).where(
        Correction.inquiry_id == inq.id)).scalars().all()
    assert all(r.redacted_at is not None and r.old_value is None
               and r.new_value is None for r in rows)
    assert {r.field: r.confirmed for r in rows} == {
        "pn": False, "werkstoff": True, "dn": False, "anschluss": True}
    assert snapshot() == before

    # scrubbed before the fact was recorded: unknown -> a correction
    session.add(Correction(
        inquiry_id=inq.id, entity="position", record_id=position.id,
        field="pn", old_value=None, new_value=None,
        actor="chef@example.com", stage="in_review", confirmed=None,
        redacted_at=datetime.now(UTC)))
    session.flush()
    assert snapshot()[0]["corrections_total"] == \
        before[0]["corrections_total"] + 1
    session.rollback()


@needs_db
def test_loader_carries_each_rounds_send_time(session):
    from app.kpi import load_trail
    from app.models import Clarification
    from app.state_machine import create_inquiry

    inq = create_inquiry(session, actor="worker:t",
                         sender_email=f"s@{uuid.uuid4().hex[:6]}.example")
    sent = datetime.now(UTC).replace(microsecond=0)
    unsent_round = Clarification(inquiry_id=inq.id, round_no=1,
                                 missing_fields=[], status="draft")
    sent_round = Clarification(inquiry_id=inq.id, round_no=2,
                               missing_fields=[], status="sent",
                               sent_at=sent)
    session.add_all([unsent_round, sent_round])
    session.flush()
    clar_sent = load_trail(session).clar_sent
    assert clar_sent[str(unsent_round.id)] is None
    assert clar_sent[str(sent_round.id)] == sent
    session.rollback()


@needs_db
def test_baseline_is_insert_only_with_actor(session):
    from app.kpi import baseline_history, current_baseline, set_baseline
    from app.models import KpiBaseline

    rows_before = session.query(KpiBaseline).count()
    first = set_baseline(session, value_hours="40",
                         measured_on=date(2026, 6, 1),
                         actor="a@example.com", note="Diagnose Juni")
    # two inserts microseconds apart can share created_at on a coarse
    # host clock (Windows), leaving the order to the random-id tiebreak;
    # what is under test is newest-first, so make "older" unambiguous
    first.created_at = first.created_at - timedelta(seconds=1)
    session.flush()
    set_baseline(session, value_hours=Decimal("36.5"),
                 measured_on=date(2026, 7, 1), actor="b@example.com")
    assert session.query(KpiBaseline).count() == rows_before + 2
    current = current_baseline(session)
    assert current.value == Decimal("36.50") and current.actor == \
        "b@example.com"
    history = baseline_history(session)
    assert [h["actor"] for h in history[:2]] == ["b@example.com",
                                                "a@example.com"]
    data = compute_kpis(session)
    assert data["details"]["time_to_quote_baseline"]["value_hours"] == 36.5
    with pytest.raises(ValueError):
        set_baseline(session, value_hours="0", measured_on=date.today(),
                     actor="x")
    # half a hundredth rounds up like the Numeric column, never to 0,00
    assert set_baseline(session, value_hours=Decimal("0.005"),
                        measured_on=date.today(), actor="x"
                        ).value == Decimal("0.01")
    with pytest.raises(ValueError):
        set_baseline(session, value_hours="5", measured_on=date.today(),
                     actor="x", metric="win_rate_pct")


@needs_db
def test_monthly_snapshot_archives_pdf_once(session, tmp_path, monkeypatch):
    from app import rawstore
    from app.config import settings
    from app.kpi_report import take_monthly_snapshot
    from app.models import KpiSnapshot

    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    snapshot, created = take_monthly_snapshot(session, "2011-03")
    assert created and snapshot.kind == "monthly"
    assert snapshot.period_start == month_period("2011-03").start
    assert "details" in snapshot.metrics
    assert not snapshot.report_ref.startswith(str(tmp_path))  # relative ref
    assert rawstore.resolve(snapshot.report_ref).read_bytes().startswith(
        b"%PDF")
    again, created_again = take_monthly_snapshot(session, "2011-03")
    assert again.id == snapshot.id and not created_again
    # the partial unique index is the hard backstop
    from sqlalchemy.exc import IntegrityError
    with pytest.raises(IntegrityError), session.begin_nested():
        session.add(KpiSnapshot(
            kind="monthly", period_start=snapshot.period_start,
            period_end=snapshot.period_end, metrics={}))
        session.flush()
    # a running month is refused (it would block the real snapshot)
    with pytest.raises(ValueError):
        take_monthly_snapshot(session, month_key(datetime.now(UTC)))


# ----------------------------------------------------------------- API

REVIEWER = "chef@example.com"


@pytest.fixture()
def client(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from app.auth import SESSION_COOKIE, make_session_token
    from app.config import settings
    from app.main import app

    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", REVIEWER)
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    c = TestClient(app)
    c.cookies.set(SESSION_COOKIE, make_session_token(REVIEWER))
    return c


@needs_db
def test_api_metrics_period_and_validation(client):
    from fastapi.testclient import TestClient

    from app.main import app

    key = month_key(datetime.now(UTC))
    r = client.get(f"/kpis/metrics?period={key}")
    assert r.status_code == 200
    body = r.json()
    assert body["period"]["key"] == key
    assert key in body["available_periods"]
    assert set(body["metrics"]) | set(body["details"]) == set(DEFINITIONS)
    assert client.get("/kpis/metrics").json()["period"]["key"] == "all"
    assert client.get("/kpis/metrics?period=2026-13").status_code == 422
    assert TestClient(app).get("/kpis/metrics").status_code == 401


@needs_db
def test_api_report_pdf(client):
    from fastapi.testclient import TestClient

    from app.main import app

    r = client.get("/kpis/report.pdf?month=2011-03")
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.content.startswith(b"%PDF")
    assert "Kennzahlen_2011-03.pdf" in r.headers["content-disposition"]
    assert client.get("/kpis/report.pdf").status_code == 200   # default
    assert client.get("/kpis/report.pdf?month=13-2026").status_code == 422
    assert TestClient(app).get("/kpis/report.pdf").status_code == 401


@needs_db
def test_api_baseline_write_is_audited(client):
    r = client.post("/kpis/baseline", json={
        "value_hours": "36,5", "measured_on": "2026-06-30",
        "note": "Diagnose-Workshop"})
    assert r.status_code == 200
    current = r.json()["current"]
    assert current["value_hours"] == 36.5
    assert current["actor"] == REVIEWER          # the session's reviewer
    assert current["measured_on"] == "2026-06-30"
    assert client.get("/kpis/baseline").json()["current"] == current
    for bad in ({"value_hours": "abc", "measured_on": "2026-06-30"},
                {"value_hours": "-3", "measured_on": "2026-06-30"},
                {"value_hours": "NaN", "measured_on": "2026-06-30"},
                {"value_hours": "12", "measured_on": "30.06.2026"},
                {"value_hours": "12"},
                # positive, but 0,00 h at the stored scale: was a 500
                {"value_hours": "0,001", "measured_on": "2026-06-30"},
                {"value_hours": "0,0049", "measured_on": "2026-06-30"}):
        response = client.post("/kpis/baseline", json=bad)
        assert response.status_code == 422, bad
    assert "0,01" in client.post("/kpis/baseline", json={
        "value_hours": "0,001", "measured_on": "2026-06-30"}
        ).json()["detail"]


@needs_db
def test_api_archived_monthly_report(client, session, tmp_path, monkeypatch):
    from app.config import settings
    from app.kpi_report import take_monthly_snapshot
    from app.models import KpiSnapshot

    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    snapshot, created = take_monthly_snapshot(session, "2011-04")
    assert created
    session.commit()     # the API reads through its own session
    try:
        listed = client.get("/kpis/snapshots").json()
        assert any(s["id"] == str(snapshot.id) and s["report"]
                   for s in listed)
        r = client.get(f"/kpis/snapshots/{snapshot.id}/report.pdf")
        assert r.status_code == 200 and r.content.startswith(b"%PDF")
        assert client.get(f"/kpis/snapshots/{uuid.uuid4()}/report.pdf"
                          ).status_code == 404
    finally:
        # test data only: the month must be free for the next run (the
        # test database persists between sessions)
        session.query(KpiSnapshot).filter(
            KpiSnapshot.id == snapshot.id).delete()
        session.commit()
