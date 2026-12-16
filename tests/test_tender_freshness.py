"""Radar data correctness + verdict freshness + bid-arc reminders
(2026-09-25): the deadline backfill from archives, expiry as a worker-
legal non-decision, deadline state computed at read time, the Prüfsystem
/ placeholder plausibility guard, reminder events, the daily chain's
stage wiring, and the byte-identical LV dedupe.

Kerndaten fixtures (kerndaten_pruefsystem.xml, kerndaten_award_no_
pubdate.xml) are real records from data.gv.at, CC BY 4.0, contact data
scrubbed."""

import json
import pathlib
import shutil
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy import select, text

from app.db import SessionLocal, engine
from app.models import (
    TenderCriterion,
    TenderDocument,
    TenderEvent,
    TenderNotice,
    TenderPosition,
    TenderProcedure,
)
from app.tenders import deadlines, kerndaten, reminders, ted
from app.tenders import procedure as machine
from app.tenders.at_eforms import eforms_deadline, eforms_deadlines

try:
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

needs_db = pytest.mark.skipif(not DB, reason="no database reachable")

FIXTURES = pathlib.Path(__file__).parent / "fixtures" / "tenders"
MARK = "freshtest"
UTC = timezone.utc
NOW = datetime(2026, 10, 1, 10, 0, tzinfo=UTC)
PROFILE = {"certs": [], "pq_registers": [], "manufacturer_certs": {},
           "qes_available": True}


# ---------------------------------------------------------- plausibility

def test_pruefsystem_validity_end_is_no_deadline():
    """Real record (Netz NÖ, 2020): a Sektoren-Prüfsystem publishes its
    validity end 2059-11-13 in DATETIME_RECEIPT_TENDERS. The parser keeps
    the published value (the row stays as the source said it); the guard
    names it and it is never presented as a deadline."""
    record = kerndaten.parse_record(
        (FIXTURES / "kerndaten_pruefsystem.xml").read_bytes(), "x:1", "u")
    assert record["deadline"].year == 2059
    assert record["notice_type"] == "competition"   # content-based family
    note = deadlines.anomaly(record["deadline"], record["publication_date"],
                             record["title"])
    assert "Prüfsystem" in note and "NICHT als Frist" in note
    assert "39 Jahre" in note


def test_placeholder_and_plausible_leads():
    published = datetime(2026, 7, 1, tzinfo=UTC)
    # 2099-12-31 placeholder on an 'unbefristet' record
    assert deadlines.anomaly(datetime(2099, 12, 31, tzinfo=UTC), published)
    # the longest real lead measured (198 days) stays a deadline
    assert deadlines.anomaly(published + timedelta(days=198),
                             published) is None
    # a deadline BEFORE publication is passed, not implausible
    assert deadlines.anomaly(published - timedelta(days=30),
                             published) is None
    # no reference, no verdict on plausibility
    assert deadlines.anomaly(datetime(2099, 1, 1, tzinfo=UTC), None) is None


def test_state_drops_implausible_lots_and_names_them():
    published = datetime(2026, 7, 1, tzinfo=UTC)
    lot1 = datetime(2026, 8, 1, 10, tzinfo=UTC)
    lot2 = datetime(2026, 8, 20, 10, tzinfo=UTC)
    state = deadlines.state_from_entries(
        [(lot2, "angebot"), (lot1, "teilnahme"),
         (datetime(2099, 12, 31, tzinfo=UTC), "angebot")], published)
    assert (state.deadline, state.kind, state.latest) == (lot1, "teilnahme",
                                                          lot2)
    assert state.anomaly is not None
    only_bad = deadlines.state_from_entries(
        [(datetime(2059, 11, 13, tzinfo=UTC), None)], published)
    assert only_bad.deadline is None and only_bad.anomaly
    assert deadlines.state_from_entries([], published) is None


def test_kerndaten_ex_post_award_has_no_publication_date_and_none_is_invented():
    """KD_*_2 ex-post records carry NO DATE_FIRST_PUBLICATION in the
    source schema (4,323 of 4,353 real result records) — the NULL is
    genuine source data. The contract conclusion date is a different
    fact and must never stand in for it."""
    record = kerndaten.parse_record(
        (FIXTURES / "kerndaten_award_no_pubdate.xml").read_bytes(),
        "x:2", "u")
    assert record["notice_type"] == "result"
    assert record["publication_date"] is None


# ------------------------------------------------------- lot deadlines

def test_ted_entries_keep_every_lot_and_the_tie_rule():
    notice = {
        "deadline-receipt-tender-date-lot": ["2026-10-20+02:00",
                                             "2026-10-05+02:00"],
        "deadline-receipt-tender-time-lot": ["10:00:00+02:00",
                                             "10:00:00+02:00"],
        "deadline-receipt-request": ["2026-10-05T10:00:00+02:00"],
    }
    entries = ted.deadline_entries(notice)
    assert len(entries) == 3
    assert max(e[0] for e in entries).day == 20      # the LAST lot
    # equal request and tender deadline -> angebot (the ratified tie)
    assert ted._deadline_and_kind(notice)["deadline_kind"] == "angebot"


def test_eforms_deadlines_expose_the_last_lot():
    xml = (FIXTURES / "eforms_ted_415918_2025.xml").read_text(
        encoding="utf-8")
    later = xml.replace("2025-07-29", "2025-08-30", 1)
    from app.tenders import safexml
    root = safexml.fromstring(later.encode("utf-8"))
    entries = eforms_deadlines(root)
    assert min(e[0] for e in entries).date().isoformat() == "2025-07-29"
    assert max(e[0] for e in entries).date().isoformat() == "2025-08-30"
    assert eforms_deadline(root)[0].date().isoformat() == "2025-07-29"


# ------------------------------------------------------------ read time

def test_days_left_counts_vienna_calendar_days():
    now = datetime(2026, 10, 1, 21, 0, tzinfo=UTC)          # 23:00 Wien
    # 00:30 Vienna on the 2nd: tomorrow in Vienna, "today" by UTC date
    assert deadlines.days_left(datetime(2026, 10, 1, 22, 30, tzinfo=UTC),
                               now) == 1
    assert deadlines.days_left(datetime(2026, 10, 1, 21, 30, tzinfo=UTC),
                               now) == 0
    assert deadlines.days_left(datetime(2026, 9, 29, tzinfo=UTC), now) < 0


def test_procedure_view_marks_a_verdict_older_than_its_deadline_stale():
    deadline = NOW - timedelta(days=2)
    procedure = SimpleNamespace(
        deadline=deadline, deadline_kind="angebot", deadline_latest=None,
        deadline_anomaly=None, assessed_at=NOW - timedelta(days=5))
    view = deadlines.procedure_view(procedure, NOW)
    assert view["deadline_passed"] and view["verdict_stale"]
    assert view["days_left"] == -2
    procedure.assessed_at = NOW - timedelta(hours=1)          # re-assessed
    assert deadlines.procedure_view(procedure, NOW)["verdict_stale"] is False
    # an anomaly never reads as "all deadlines passed"
    procedure.deadline_anomaly = "Platzhalter"
    assert deadlines.procedure_view(procedure,
                                    NOW)["all_deadlines_passed"] is False


# --------------------------------------------------------- P-machine

def test_expiry_is_a_worker_legal_non_decision():
    """'expired' is the engine's archival finding, not a bid decision:
    no expiry edge is human-only, no edge leads from it into a decision,
    and the bid arc never expires (a human decision is never
    overridden)."""
    P = machine.P
    assert machine.ALLOWED[P.EXPIRED] == {P.ASSESSED, P.CLOSED}
    touching = {(a, b) for (a, b) in machine.HUMAN_ONLY
                if P.EXPIRED in (a, b)}
    assert touching == set()
    into_expired = {src for src, targets in machine.ALLOWED.items()
                    if P.EXPIRED in targets}
    assert into_expired == {P.SCREENED, P.DOCS_PENDING, P.ASSESSED}
    # walking only WORKER-legal edges from expired never reaches a
    # decision — the way to a bid runs through the human edge
    seen, frontier = set(), [P.EXPIRED]
    while frontier:
        node = frontier.pop()
        for target in machine.ALLOWED[node]:
            if (node, target) in machine.HUMAN_ONLY or target in seen:
                continue
            seen.add(target)
            frontier.append(target)
    assert P.DECIDED_BID not in seen and P.DECIDED_PASS not in seen


# ----------------------------------------------------------- verdict

@needs_db
def test_verdict_carries_absolute_dates_never_a_day_count(session):
    procedure = _procedure(session, NOW + timedelta(days=11))
    from app.tenders.gonogo import assess_procedure
    reasons = assess_procedure(session, procedure, PROFILE, now=NOW).reasons
    assert "läuft noch" not in reasons
    local = (NOW + timedelta(days=11)).astimezone(deadlines.VIENNA)
    assert f"bis {local:%d.%m.%Y}" in reasons


# ---------------------------------------------------------- reminders

def _bid(deadline, status="decided_bid", kind="angebot", anomaly=None):
    return SimpleNamespace(id=uuid.uuid4(), status=status,
                           deadline=deadline, deadline_kind=kind,
                           deadline_anomaly=anomaly)


def test_reminder_thresholds_fire_the_tightest_due_one_only():
    due = reminders.due_reminders(_bid(NOW + timedelta(days=7)),
                                  PROFILE, NOW)
    assert [r["kind"] for r in due] == ["frist_t7"]
    # decided at T-2: T-3 once, never a late T-7
    due = reminders.due_reminders(_bid(NOW + timedelta(days=2)),
                                  PROFILE, NOW)
    assert [r["kind"] for r in due][0] == "frist_t3"
    same_day = reminders.due_reminders(_bid(NOW + timedelta(hours=3)),
                                       PROFILE, NOW)
    assert same_day[0]["kind"] == "frist_t1"
    assert "heute" in same_day[0]["text"]
    assert reminders.due_reminders(_bid(NOW + timedelta(days=12)),
                                   PROFILE, NOW) == []


def test_reminders_expiry_unknown_and_scope():
    passed = reminders.due_reminders(_bid(NOW - timedelta(hours=1),
                                          status="package_draft"),
                                     PROFILE, NOW)
    assert [r["kind"] for r in passed] == ["frist_abgelaufen"]
    unknown = reminders.due_reminders(_bid(None, anomaly="Prüfsystem"),
                                      PROFILE, NOW)
    assert unknown[0]["kind"] == "frist_unbekannt"
    assert "Prüfsystem" in unknown[0]["text"]
    # outside the bid arc: nothing (assessed/expired/submitted/closed)
    for status in ("assessed", "expired", "submitted", "closed"):
        assert reminders.due_reminders(_bid(NOW + timedelta(days=1),
                                            status=status),
                                       PROFILE, NOW) == []


def test_multi_lot_reminders_follow_the_open_lot():
    """Reproduced: lot 1 closed yesterday, lot 2 (deadline_latest) closes
    in two days. The reminders read only the earliest lot: one
    'frist_abgelaufen … Verfahren schließen' for a live bid, and no T-3
    / T-1 before the real remaining deadline — while the verdict, the
    desk view and the evidence Stichtag all treated lot 2 as open."""
    bid = _bid(NOW - timedelta(days=1), status="package_draft")
    bid.deadline_latest = NOW + timedelta(days=2)
    due = reminders.due_reminders(bid, PROFILE, NOW)
    kinds = [r["kind"] for r in due]
    assert "frist_abgelaufen" not in kinds
    assert kinds[:2] == ["los_frist_abgelaufen", "frist_t3"]
    assert "weitere Lose offen" in due[0]["text"]
    assert "schließen" not in due[0]["text"]
    stamps = {r["kind"]: r["deadline"] for r in due}
    assert stamps["los_frist_abgelaufen"] == reminders._stamp(bid.deadline)
    assert stamps["frist_t3"] == reminders._stamp(bid.deadline_latest)
    assert "letzten Loses" in due[1]["text"]
    # the day before lot 2 closes: T-1 for lot 2
    later = reminders.due_reminders(bid, PROFILE, NOW + timedelta(days=1))
    assert ("frist_t1", reminders._stamp(bid.deadline_latest)) in \
        {(r["kind"], r["deadline"]) for r in later}
    # latest start works back from lot 2 (QES unconfirmed: 4 lead days)
    unconfirmed = reminders.due_reminders(
        bid, {**PROFILE, "qes_available": None}, NOW)
    assert "spaetester_start" in [r["kind"] for r in unconfirmed]
    # every lot closed: now it is 'abgelaufen', keyed by the last lot
    closed = reminders.due_reminders(bid, PROFILE, NOW + timedelta(days=3))
    assert [(r["kind"], r["deadline"]) for r in closed] == [
        ("frist_abgelaufen", reminders._stamp(bid.deadline_latest))]
    assert "letzten Loses" in closed[0]["text"]


def test_multi_lot_schedule_works_back_from_the_open_lot():
    from app.tenders.package import submission_schedule
    bid = _bid(NOW - timedelta(days=1), status="package_draft")
    bid.deadline_latest = NOW + timedelta(days=12)
    schedule = submission_schedule(bid, {"todos": []},
                                   {**PROFILE, "qes_available": None}, NOW)
    assert schedule["status"] == "ok"
    assert schedule["frist"].startswith(
        (NOW + timedelta(days=12)).astimezone(deadlines.VIENNA)
        .date().isoformat())
    assert schedule["spaetester_start"] == (
        NOW + timedelta(days=8)).astimezone(deadlines.VIENNA) \
        .date().isoformat()
    assert "frühesten Loses" in schedule["hinweis"]
    closed = submission_schedule(bid, {"todos": []}, PROFILE,
                                 NOW + timedelta(days=13))
    assert closed["status"] == "abgelaufen"
    assert closed["frist"].startswith(
        (NOW + timedelta(days=12)).astimezone(deadlines.VIENNA)
        .date().isoformat())


def test_latest_start_follows_the_working_backwards_schedule():
    """QES not confirmed -> 1 buffer day + 3 QES days: with the deadline
    in 3 days the latest start has passed; in 12 days it has not."""
    profile = {**PROFILE, "qes_available": None}
    due = reminders.due_reminders(_bid(NOW + timedelta(days=3)),
                                  profile, NOW)
    assert "spaetester_start" in [r["kind"] for r in due]
    later = reminders.due_reminders(_bid(NOW + timedelta(days=12)),
                                    profile, NOW)
    assert later == []


# ------------------------------------------------------- chain wiring

class _FakeSession:
    def __init__(self):
        self.commits = 0

    def commit(self):
        self.commits += 1

    def rollback(self):
        pass

    def close(self):
        pass


def test_chain_runs_every_stage_in_order_and_contains_failures(monkeypatch):
    import app.db as db_mod
    import app.tenders.assess as assess_mod
    import app.tenders.documents as documents_mod
    import app.tenders.evidence_status as evidence_mod
    import app.tenders.poll as poll_mod
    import app.tenders.profile as profile_mod
    import app.tenders.reminders as reminders_mod
    import app.workers.tenders as wt

    order = []

    def stage(name, result=None, boom=False):
        def run(*args, **kwargs):
            order.append(name)
            if boom:
                raise RuntimeError(f"{name} kaputt")
            return result if result is not None else {}
        return run

    monkeypatch.setattr(db_mod, "SessionLocal", _FakeSession)
    monkeypatch.setattr(poll_mod, "poll", stage("poll"))
    monkeypatch.setattr(documents_mod, "collect_links", stage("collect"))
    monkeypatch.setattr(documents_mod, "collect_eforms", stage("eforms"))
    monkeypatch.setattr(assess_mod, "run_criteria", stage("assess"))
    monkeypatch.setattr(assess_mod, "reassess_open",
                        stage("reassess", boom=True))
    monkeypatch.setattr(reminders_mod, "emit_reminders",
                        stage("reminders", {"failed": 1, "emitted": 2}))
    monkeypatch.setattr(profile_mod, "load_profile", dict)
    monkeypatch.setattr(evidence_mod, "expiring_summary",
                        stage("evidence", boom=True))
    rearmed = []
    monkeypatch.setattr(wt, "_rearm", lambda: rearmed.append(1))

    with pytest.raises(RuntimeError) as exc:
        wt.tender_poll_job()
    assert order == ["poll", "collect", "eforms", "assess", "reassess",
                     "reminders", "evidence"]  # a dead stage stops nothing
    message = str(exc.value)
    assert "reassess: reassess kaputt" in message
    assert "reminders: 1 procedure(s) failed" in message
    assert "evidence: evidence kaputt" in message
    assert rearmed == [1]                    # the chain stays alive


def test_chain_prints_the_evidence_expiry_summary(monkeypatch, caplog):
    import app.db as db_mod
    import app.tenders.assess as assess_mod
    import app.tenders.documents as documents_mod
    import app.tenders.evidence_status as evidence_mod
    import app.tenders.poll as poll_mod
    import app.tenders.profile as profile_mod
    import app.tenders.reminders as reminders_mod
    import app.workers.tenders as wt

    monkeypatch.setattr(db_mod, "SessionLocal", _FakeSession)
    for mod, name in ((poll_mod, "poll"), (documents_mod, "collect_links"),
                      (documents_mod, "collect_eforms"),
                      (assess_mod, "run_criteria"),
                      (assess_mod, "reassess_open"),
                      (reminders_mod, "emit_reminders")):
        monkeypatch.setattr(mod, name, lambda *a, **k: {})
    monkeypatch.setattr(profile_mod, "load_profile", dict)
    summary = {"stand": "x", "soon_days": 60, "abgelaufen": [
        {"id": "1", "kind": "zertifikat", "title": "ISO 9001",
         "detail": "abgelaufen am 01.09.2026"}],
        "laeuft_bald_ab": [], "noch_nicht_gueltig": []}
    monkeypatch.setattr(evidence_mod, "expiring_summary",
                        lambda session: summary)
    monkeypatch.setattr(wt, "_rearm", lambda: None)

    with caplog.at_level("WARNING"):
        stats = wt.tender_poll_job()
    assert stats["evidence"] == {"warnings": 1}
    assert "Nachweis abgelaufen: [zertifikat] ISO 9001" in caplog.text


def test_chain_guard_is_the_shared_scheduled_registry_guard(monkeypatch):
    import app.workers.queue as q
    import app.workers.tenders as wt
    calls = []
    monkeypatch.setattr(q, "chain_already_armed",
                        lambda name, queue="followup":
                        calls.append((name, queue)) or True)
    assert wt._already_armed() is True
    assert calls == [("tender_poll_job", "tenders")]


def test_start_chain_is_idempotent_and_dormant_without_sources(monkeypatch):
    import app.workers.queue as q
    import app.workers.tenders as wt
    from app.config import settings

    started = []
    monkeypatch.setattr(q, "enqueue", lambda *a, **k: started.append(k)
                        or SimpleNamespace(id="job-1"))
    monkeypatch.setattr(settings, "tender_sources", "")
    assert wt.start_chain()["status"] == "dormant"

    monkeypatch.setattr(settings, "tender_sources", "ted")
    monkeypatch.setattr(wt, "_already_armed", lambda: True)
    monkeypatch.setattr(wt, "_queued_or_running", lambda: False)
    assert wt.start_chain()["status"] == "already_armed"
    monkeypatch.setattr(wt, "_already_armed", lambda: False)
    monkeypatch.setattr(wt, "_queued_or_running", lambda: True)
    assert wt.start_chain()["status"] == "already_armed"
    assert started == []

    monkeypatch.setattr(wt, "_queued_or_running", lambda: False)
    result = wt.start_chain()
    assert result == {"status": "started", "job_id": "job-1"}
    assert started[0]["job_timeout"] == wt.TENDER_JOB_TIMEOUT


# ================================================= DB-backed guards

@pytest.fixture()
def session(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    s = SessionLocal()
    yield s
    s.rollback()
    notices = s.execute(select(TenderNotice.id).where(
        TenderNotice.source_notice_id.like(f"{MARK}%"))).scalars().all()
    procedures = s.execute(select(TenderProcedure.id).where(
        TenderProcedure.procedure_key.like(f"%{MARK}%"))).scalars().all()
    if notices:
        s.query(TenderPosition).filter(
            TenderPosition.notice_id.in_(notices)).delete(
            synchronize_session=False)
        s.query(TenderDocument).filter(
            TenderDocument.notice_id.in_(notices)).delete(
            synchronize_session=False)
    if procedures:
        for model in (TenderCriterion, TenderEvent):
            s.query(model).filter(model.procedure_id.in_(procedures)).delete(
                synchronize_session=False)
        s.query(TenderProcedure).filter(
            TenderProcedure.id.in_(procedures)).delete(
            synchronize_session=False)
    if notices:
        s.query(TenderNotice).filter(TenderNotice.id.in_(notices)).delete(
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


def _link(session, procedure, notice):
    """The criteria row that makes a notice one of the procedure's
    publications (the deadline recompute walks these)."""
    session.add(TenderCriterion(
        procedure_id=procedure.id, notice_id=notice.id,
        extraction_run=uuid.uuid4(), family="sonstig", code="none-found",
        binds="bidder", verbatim_quote=None, description="test",
        source_tier="structured", curable=None, extraction="deterministic"))
    session.flush()


def _procedure(session, deadline, path=("screened", "assessed"),
               **notice_overrides):
    values = {"deadline": deadline, "deadline_kind": "angebot",
              "publication_date": (deadline or NOW) - timedelta(days=30)}
    values.update(notice_overrides)
    notice = _notice(session, **values)
    procedure = machine.procedure_for_notice(session, notice, "worker:t")
    _link(session, procedure, notice)
    for status in path:
        actor = ("chef@example.com"
                 if status in ("decided_bid", "decided_pass") else "worker:t")
        machine.transition(session, procedure, machine.P(status), actor)
    session.flush()
    return procedure


def _events(session, procedure, event):
    return session.execute(select(TenderEvent).where(
        TenderEvent.procedure_id == procedure.id,
        TenderEvent.event == event)).scalars().all()


@needs_db
def test_passed_deadline_expires_the_procedure_once_and_idempotently(
        session):
    from app.tenders.assess import refresh_procedure
    procedure = _procedure(session, NOW - timedelta(days=3))
    out = refresh_procedure(session, procedure, PROFILE, NOW)
    assert out["expired"] and procedure.status == "expired"
    assert procedure.verdict == "no-go"
    trail = _events(session, procedure, "transition")
    assert any(e.to_status == "expired" and e.actor.startswith("worker:")
               for e in trail)
    # a second daily run changes nothing and writes nothing
    before = session.execute(select(TenderEvent).where(
        TenderEvent.procedure_id == procedure.id)).scalars().all()
    again = refresh_procedure(session, procedure, PROFILE,
                              NOW + timedelta(hours=1))
    assert not any(again.values())
    after = session.execute(select(TenderEvent).where(
        TenderEvent.procedure_id == procedure.id)).scalars().all()
    assert len(after) == len(before)


@needs_db
def test_human_decisions_never_expire(session):
    """The bid decision stays the human's: a decided_bid (or pass)
    procedure past its deadline is NOT moved — the bid arc gets a
    reminder instead."""
    from app.tenders.assess import refresh_procedure
    bid = _procedure(session, NOW - timedelta(days=1),
                     path=("screened", "assessed", "decided_bid"))
    passed = _procedure(session, NOW - timedelta(days=1),
                        path=("screened", "assessed", "decided_pass"))
    for procedure in (bid, passed):
        refresh_procedure(session, procedure, PROFILE, NOW)
    assert (bid.status, passed.status) == ("decided_bid", "decided_pass")
    # and a worker still cannot take the human edges out of expired
    expired = _procedure(session, NOW - timedelta(days=1))
    refresh_procedure(session, expired, PROFILE, NOW)
    with pytest.raises(machine.IllegalTransition):
        machine.transition(session, expired, machine.P.DECIDED_BID,
                           "chef@example.com")


@needs_db
def test_multi_lot_procedure_expires_only_after_the_last_lot(session,
                                                             tmp_path):
    """Seven lots; the first closes 2026-09-29, the rest 2026-10-06. The
    earliest-lot rule answers 'act by when' — it must not archive a
    procedure whose later lots are still open, nor call it a no-go."""
    from app.tenders.assess import refresh_procedure
    xml = (FIXTURES / "eforms_ted_415918_2025.xml").read_text(
        encoding="utf-8")
    xml = xml.replace("2025-07-29", "2026-10-06").replace(
        "2026-10-06", "2026-09-29", 1)
    procedure = _procedure(
        session, NOW - timedelta(days=2),
        publication_date=datetime(2026, 9, 1, tzinfo=UTC),
        eforms_ref=_archive(tmp_path, "tenders/eforms/lots.xml",
                            xml.encode("utf-8")))
    out = refresh_procedure(session, procedure, PROFILE, NOW)
    assert procedure.status == "assessed" and not out["expired"]
    assert procedure.deadline.date().isoformat() == "2026-09-29"
    assert procedure.deadline_latest.date().isoformat() == "2026-10-06"
    assert procedure.verdict != "no-go"
    assert "weitere Lose offen" in procedure.verdict_reasons
    later = refresh_procedure(session, procedure, PROFILE,
                              datetime(2026, 10, 7, tzinfo=UTC))
    assert later["expired"] and procedure.status == "expired"


@needs_db
def test_fristerstreckung_reopens_an_expired_procedure(session):
    from app.tenders.assess import refresh_procedure
    procedure = _procedure(session, NOW - timedelta(days=2))
    refresh_procedure(session, procedure, PROFILE, NOW)
    assert procedure.status == "expired"
    original = session.execute(select(TenderNotice).where(
        TenderNotice.id.in_(select(TenderCriterion.notice_id).where(
            TenderCriterion.procedure_id == procedure.id)))).scalars().one()
    corrigendum = _notice(session, procedure_id=original.procedure_id,
                          deadline=NOW + timedelta(days=9),
                          deadline_kind="angebot",
                          publication_date=NOW - timedelta(days=1))
    _link(session, procedure, corrigendum)
    out = refresh_procedure(session, procedure, PROFILE, NOW)
    assert out["reopened"] and procedure.status == "assessed"
    assert procedure.deadline == NOW + timedelta(days=9)
    assert _events(session, procedure, "deadline_recomputed")


@needs_db
def test_pruefsystem_procedure_has_no_deadline_and_never_expires(
        session, tmp_path):
    """End to end on the real record: harvest -> the 2059 date is named
    as an anomaly, the deadline is unknown, the verdict says so, and the
    expiry step infers nothing from it."""
    from app.tenders.assess import harvest_notice_criteria, refresh_procedure
    payload = (FIXTURES / "kerndaten_pruefsystem.xml").read_bytes()
    record = kerndaten.parse_record(payload, f"{MARK}-kd", "u")
    target = tmp_path / "tenders" / "kerndaten" / "p.xml"
    target.parent.mkdir(parents=True)
    target.write_bytes(payload)
    notice = _notice(session, source="kerndaten",
                     source_notice_id=f"{MARK}-kd-{uuid.uuid4().hex[:6]}",
                     procedure_id=f"{MARK}-{record['procedure_id']}",
                     title=record["title"], buyer_country="AT",
                     publication_date=record["publication_date"],
                     deadline=record["deadline"],
                     raw_ref="tenders/kerndaten/p.xml")
    harvest_notice_criteria(session, notice, profile=PROFILE)
    procedure = machine.procedure_for_notice(session, notice, "worker:t")
    assert procedure.deadline is None
    assert "Prüfsystem" in procedure.deadline_anomaly
    assert procedure.verdict == "unknown"
    assert "Frist unplausibel" in procedure.verdict_reasons
    refresh_procedure(session, procedure, PROFILE,
                      datetime(2060, 1, 1, tzinfo=UTC))
    assert procedure.status == "assessed"          # nothing inferred
    assert notice.deadline.year == 2059            # publication as-is


@needs_db
def test_reassess_open_contains_a_broken_procedure(session, monkeypatch):
    from app.tenders import assess
    good = _procedure(session, NOW - timedelta(days=3))
    bad = _procedure(session, NOW - timedelta(days=3))
    real = assess.refresh_procedure

    def flaky(sess, procedure, profile=None, now=None):
        if procedure.id == bad.id:
            raise RuntimeError("kaputt")
        return real(sess, procedure, profile, now)

    monkeypatch.setattr(assess, "refresh_procedure", flaky)
    stats = assess.reassess_open(session, PROFILE, NOW,
                                 procedure_ids=[good.id, bad.id])
    assert stats["failed"] == 1 and stats["expired"] == 1
    assert good.status == "expired"


@needs_db
def test_reminders_are_idempotent_and_rearm_on_a_new_deadline(session):
    procedure = _procedure(session, NOW + timedelta(days=2),
                           path=("screened", "assessed", "decided_bid"))
    first = reminders.emit_reminders(session, PROFILE, NOW,
                                     procedure_ids=[procedure.id])
    assert first["emitted"] >= 1
    kinds = [e.detail["kind"] for e in _events(session, procedure,
                                               "reminder")]
    assert "frist_t3" in kinds
    assert all(e.actor == reminders.ACTOR
               for e in _events(session, procedure, "reminder"))
    again = reminders.emit_reminders(session, PROFILE,
                                     NOW + timedelta(hours=2),
                                     procedure_ids=[procedure.id])
    assert again["emitted"] == 0
    # a Fristerstreckung is a new deadline: its reminders are new facts
    procedure.deadline = NOW + timedelta(days=6)
    session.flush()
    moved = reminders.emit_reminders(session, PROFILE, NOW,
                                     procedure_ids=[procedure.id])
    assert moved["emitted"] >= 1
    active = reminders.active_reminders(session, [procedure])[procedure.id]
    assert {r["kind"] for r in active} == {"frist_t7"}   # current only


@needs_db
def test_multi_lot_reminders_are_emitted_once_and_shown_on_the_desk(
        session):
    procedure = _procedure(session, NOW - timedelta(days=1),
                           path=("screened", "assessed", "decided_bid"))
    procedure.deadline_latest = NOW + timedelta(days=2)
    session.flush()
    first = reminders.emit_reminders(session, PROFILE, NOW,
                                     procedure_ids=[procedure.id])
    again = reminders.emit_reminders(session, PROFILE,
                                     NOW + timedelta(hours=3),
                                     procedure_ids=[procedure.id])
    assert first["emitted"] == 2 and again["emitted"] == 0
    kinds = {e.detail["kind"] for e in _events(session, procedure,
                                               "reminder")}
    assert kinds == {"los_frist_abgelaufen", "frist_t3"}
    active = reminders.active_reminders(session, [procedure])[procedure.id]
    assert {r["kind"] for r in active} == kinds


@needs_db
def test_desk_api_serves_read_time_deadline_state_and_reminders(
        session, monkeypatch):
    from fastapi.testclient import TestClient

    from app.auth import SESSION_COOKIE, make_session_token
    from app.config import settings
    from app.main import app

    real_now = datetime.now(UTC)
    bid = _procedure(session, real_now + timedelta(days=2, hours=1),
                     path=("screened", "assessed", "decided_bid"))
    reminders.emit_reminders(session, PROFILE, real_now,
                             procedure_ids=[bid.id])
    stale = _procedure(session, real_now - timedelta(days=1))
    stale.assessed_at = real_now - timedelta(days=10)
    session.commit()

    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", "chef@example.com")
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE, make_session_token("chef@example.com"))

    rows = client.get("/tenders/procedures",
                      params={"status": "decided_bid", "limit": 500}).json()
    row = next(r for r in rows if r["id"] == str(bid.id))
    assert row["days_left"] in (2, 3)
    assert row["deadline_kind"] == "angebot"
    assert row["reminders"] and row["reminders"][0]["kind"] == "frist_t3"

    detail = client.get(f"/tenders/procedures/{stale.id}").json()
    assert detail["deadline_passed"] and detail["verdict_stale"]
    assert detail["assessed_at"] is not None
    assert detail["reminders"] == []


@needs_db
def test_radar_list_names_implausible_deadlines_and_missing_dates(
        session, monkeypatch):
    from fastapi.testclient import TestClient

    from app.auth import SESSION_COOKIE, make_session_token
    from app.config import settings
    from app.main import app

    record = kerndaten.parse_record(
        (FIXTURES / "kerndaten_pruefsystem.xml").read_bytes(), "x", "u")
    pruef = _notice(session, source="kerndaten", title=record["title"],
                    publication_date=record["publication_date"],
                    deadline=record["deadline"])
    award = _notice(session, source="kerndaten", notice_type="result",
                    publication_date=None)
    session.commit()
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", "chef@example.com")
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE, make_session_token("chef@example.com"))
    rows = {r["id"]: r for r in client.get(
        "/tenders", params={"limit": 500}).json()}
    assert "Prüfsystem" in rows[str(pruef.id)]["deadline_anomaly"]
    assert "Ex-post" in rows[str(award.id)]["publication_note"]


def test_browser_reload_of_the_desk_gets_the_app_not_json(tmp_path,
                                                          monkeypatch):
    """/tenders is both the desk page and the notice-list API: a reload
    in the browser served raw JSON (or a 401) instead of the app. Page
    navigations ask for text/html; the UI's fetch() calls do not."""
    from fastapi.testclient import TestClient

    import app.main as main_mod
    (tmp_path / "index.html").write_text("<html>desk</html>",
                                         encoding="utf-8")
    monkeypatch.setattr(main_mod, "UI_DIST", tmp_path)
    client = TestClient(main_mod.app)
    page = client.get("/tenders", headers={
        "accept": "text/html,application/xhtml+xml,*/*;q=0.8"})
    assert page.status_code == 200 and "desk" in page.text
    api = client.get("/tenders", headers={"accept": "*/*"})
    assert api.status_code in (401, 403)          # still the gated API


# ------------------------------------------------ B1 deadline backfill

def _archive(tmp_path, relative, payload: bytes) -> str:
    target = tmp_path / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(payload)
    return relative


@needs_db
def test_reparse_deadlines_backfills_bt1311_from_the_eforms_archive(
        session, tmp_path):
    """Real shape: a TED search payload archived BEFORE BT-1311 was
    requested (no 'deadline-receipt-request' key) of a two-stage
    procedure — no deadline on the row. The full eForms XML of the same
    publication carries the Teilnahmefrist; the operator reparse fills
    the row, the procedure follows, and a second run changes nothing."""
    from app.tenders.poll import reparse_deadlines

    old_json = json.dumps({"publication-number": "123005-2026"}).encode()
    two_stage = _notice(
        session, deadline=None, deadline_kind=None,
        publication_date=datetime(2026, 2, 20, tzinfo=UTC),
        raw_ref=_archive(tmp_path, "tenders/ted/a.json", old_json),
        eforms_ref=_archive(tmp_path, "tenders/eforms/a.xml",
                            (FIXTURES / "eforms_ted_123005_2026.xml")
                            .read_bytes()))
    procedure = machine.procedure_for_notice(session, two_stage, "worker:t")
    _link(session, procedure, two_stage)
    machine.transition(session, procedure, machine.P.SCREENED, "worker:t")
    machine.transition(session, procedure, machine.P.ASSESSED, "worker:t")
    # angebot-only payload: the kind was simply never written
    tender_json = json.dumps({
        "deadline-receipt-tender-date-lot": ["2026-11-02+01:00"],
        "deadline-receipt-tender-time-lot": ["10:00:00+01:00"]}).encode()
    one_stage = _notice(
        session, deadline=datetime(2026, 11, 2, 9, tzinfo=UTC),
        deadline_kind=None,
        raw_ref=_archive(tmp_path, "tenders/ted/b.json", tender_json))
    broken = _notice(session, raw_ref=_archive(
        tmp_path, "tenders/ted/c.json", b"{not json"))
    doee = _notice(session, source="doee", deadline=None)
    marker = _notice(session, source="kerndaten", notice_type="other",
                     raw_ref=_archive(tmp_path, "tenders/kerndaten/d.xml",
                                      b"ungueltige Datensatz-URL"))
    missing = _notice(session, raw_ref="tenders/ted/nowhere.json")
    session.commit()
    ids = [n.id for n in (two_stage, one_stage, broken, doee, marker,
                          missing)]

    stats = reparse_deadlines(notice_ids=ids)
    assert (stats["changed"], stats["failed"], stats["by_design"],
            stats["unparseable"], stats["no_archive"]) == (2, 1, 1, 1, 1)
    session.expire_all()
    assert two_stage.deadline_kind == "teilnahme"
    assert two_stage.deadline == datetime(2026, 3, 5, 9, tzinfo=UTC)
    assert one_stage.deadline_kind == "angebot"
    assert doee.deadline is None                  # the row as published
    procedure = session.get(TenderProcedure, procedure.id)
    assert procedure.deadline_kind == "teilnahme"
    assert stats["procedures"]["deadline_changed"] == 1

    again = reparse_deadlines(notice_ids=ids)
    assert again["changed"] == 0 and again["unchanged"] == 2
    assert again["procedures"]["deadline_changed"] == 0


# ------------------------------------------------- B6 byte-identical LV

@needs_db
def test_same_content_is_one_document_whatever_its_name(session, tmp_path):
    from app.tenders import documents
    notice = _notice(session)
    payload = (FIXTURES / "gaeb_x83_valves.xml").read_bytes()
    first = documents._save_file(session, notice.id, "https://x/LV.x83",
                                 "LV.x83", payload, None, "direkt")
    second = documents._save_file(session, notice.id, "https://x/u.zip",
                                  "Leistungsverzeichnis.x83", payload,
                                  None, "aus ZIP")
    assert second.id == first.id
    rows = session.execute(select(TenderDocument).where(
        TenderDocument.notice_id == notice.id)).scalars().all()
    assert len(rows) == 1
    assert len(list((tmp_path / "tenders" / "documents").iterdir())) == 1
    other = documents._save_file(session, notice.id, "https://x/v2.x83",
                                 "LV.x83", payload + b"\n", None, "neu")
    assert other.id != first.id                   # different bytes


@needs_db
def test_ingest_lv_refuses_identical_bytes_even_with_force(
        session, tmp_path, monkeypatch):
    """The real duplicate (459301-2026: sa_sample_result.d83 attached
    twice, 62 positions stored twice) came from --force, used to see the
    same LV against a second catalog batch."""
    import runpy
    import sys

    notice = _notice(session)
    session.commit()
    original = tmp_path / "LV.x83"
    shutil.copyfile(FIXTURES / "gaeb_x83_valves.xml", original)

    def run(path, *extra):
        monkeypatch.setattr(sys, "argv", ["ingest_lv", str(path),
                                          "--notice", str(notice.id),
                                          *extra])
        runpy.run_module("scripts.ingest_lv", run_name="__main__")

    def document_count():
        session.expire_all()
        return len(session.execute(select(TenderDocument).where(
            TenderDocument.notice_id == notice.id)).scalars().all())

    run(original)
    with pytest.raises(SystemExit) as exc:
        run(original, "--force")
    assert "byte-identical" in str(exc.value)
    renamed = tmp_path / "Leistungsverzeichnis_Kopie.x83"
    shutil.copyfile(original, renamed)
    with pytest.raises(SystemExit) as exc:
        run(renamed)                              # other name, same bytes
    assert "byte-identical" in str(exc.value)
    assert document_count() == 1
    # --force keeps its purpose: a REVISED file under the old name
    original.write_bytes(original.read_bytes() + b"\n")
    with pytest.raises(SystemExit):
        run(original)                             # the name guard stands
    run(original, "--force")
    assert document_count() == 2
