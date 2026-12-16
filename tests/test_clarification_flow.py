"""The money-moment loop, end to end with stubbed LLM + SMTP: gap found ->
draft waits -> human approves (gate enforced) -> sent + threaded -> reply
routes home -> clarification answered -> pipeline resumes. Plus round cap
and expiry. Auto-skips without a database."""

import uuid
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

import app.mailer as mailer_mod
import app.workers.gap_check as gap_worker
from app.config import settings
from app.drafting import DraftResult
from app.intake import ingest_eml
from app.main import app
from app.models import Clarification, Inquiry, OutboundMessage, Position
from app.state_machine import S, create_inquiry, transition
from app.workers.drafting import expire_clarification_job, send_clarification_job
from app.workers.gap_check import run_gap_check

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

pytestmark = pytest.mark.skipif(not DB, reason="no database reachable")


class FakeSMTP:
    sent = []

    def __init__(self, *a, **k):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def starttls(self, context=None):
        pass

    def login(self, *a):
        pass

    def send_message(self, msg):
        FakeSMTP.sent.append(msg)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    monkeypatch.setattr(settings, "smtp_host", "smtp.test.invalid")
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", "chef@example.com")
    monkeypatch.setattr(mailer_mod.smtplib, "SMTP", FakeSMTP)
    monkeypatch.setattr(
        gap_worker, "draft_clarification",
        lambda session, inquiry, report, matrix, **kw: DraftResult(
            subject="AW: Anfrage",
            body="Sehr geehrte Damen und Herren,\n\nwelche Druckstufe (PN) "
                 "benötigen Sie für Position 1?\n"))
    import app.workers.queue as q
    monkeypatch.setattr(q, "enqueue", lambda *a, **k: None)
    monkeypatch.setattr(q, "enqueue_at", lambda *a, **k: None)
    FakeSMTP.sent = []
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


def gap_inquiry(session, specs=None, sender=None):
    """An inquiry manufactured at gap_check with one incomplete position."""
    inq = create_inquiry(
        session, actor="worker:test",
        sender_email=sender or f"k@{uuid.uuid4().hex[:8]}-loop.example")
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK):
        transition(session, inq, to, actor="worker:test")
    session.add(Position(
        inquiry_id=inq.id, line_no=1, quantity=2, unit="Stk",
        product_family="kugelhahn",
        specs=specs or {"dn": 15, "werkstoff": "1.4408", "anschluss": "AG"},
        confidence={}))
    session.commit()
    return inq.id


def test_clean_inquiry_goes_to_matching(env):
    iid = gap_inquiry(env, specs={"dn": 15, "pn": 40, "werkstoff": "1.4408",
                                  "anschluss": "AG"})
    run_gap_check(str(iid))
    env.expire_all()
    assert env.get(Inquiry, iid).status == "matching"


def test_gap_drafts_and_waits_for_human(env):
    iid = gap_inquiry(env)  # pn missing (required for kugelhahn)
    run_gap_check(str(iid))
    env.expire_all()
    assert env.get(Inquiry, iid).status == "gap_check"  # waits, not sent
    (c,) = env.execute(select(Clarification).where(
        Clarification.inquiry_id == iid)).scalars().all()
    assert c.status == "draft" and c.round_no == 1
    assert {"line_no": 1, "field": "pn", "kind": "missing"} in c.missing_fields
    assert "Druckstufe" in c.draft_email


def test_approval_gate_and_send_and_reply_loop(env):
    iid = gap_inquiry(env)
    run_gap_check(str(iid))
    env.expire_all()
    (c,) = env.execute(select(Clarification).where(
        Clarification.inquiry_id == iid)).scalars().all()

    from app.auth import SESSION_COOKIE, make_session_token

    client = TestClient(app)
    # the gate, S5 edition: no session -> no approval, full stop
    assert client.post(f"/clarifications/{c.id}/approve").status_code == 401
    # a logged-in reviewer (allowlisted human) can
    client.cookies.set(SESSION_COOKIE, make_session_token("chef@example.com"))
    r = client.post(f"/clarifications/{c.id}/approve")
    assert r.status_code == 200 and r.json()["actor"] == "chef@example.com"
    env.expire_all()
    assert env.get(Clarification, c.id).status == "approved"
    # approving twice is a visible conflict, not a double-send
    assert client.post(f"/clarifications/{c.id}/approve").status_code == 409

    # send (job normally enqueued; called directly here)
    send_clarification_job(str(c.id))
    env.expire_all()
    assert env.get(Clarification, c.id).status == "sent"
    assert env.get(Inquiry, iid).status == "awaiting_clarification"
    (out,) = env.execute(select(OutboundMessage).where(
        OutboundMessage.inquiry_id == iid)).scalars().all()
    assert out.message_id_header and len(FakeSMTP.sent) == 1

    # customer replies -> routes home via OUR message-id, loop resumes
    reply = EmailMessage()
    reply["From"] = env.get(Inquiry, iid).sender_email
    reply["Subject"] = "AW: Anfrage"
    reply["Message-ID"] = f"<{uuid.uuid4()}@kunde.example>"
    reply["In-Reply-To"] = out.message_id_header
    reply.set_content("PN40 bitte. Danke!")
    result = ingest_eml(env, reply.as_bytes())
    env.commit()
    assert result.status == "attached" and result.resumed
    env.expire_all()
    assert env.get(Inquiry, iid).status == "extracting"
    assert env.get(Clarification, c.id).status == "answered"
    assert env.get(Clarification, c.id).reply_message_id is not None


def test_round_cap_parks_instead_of_nagging(env):
    iid = gap_inquiry(env)
    for round_no in (1, 2):
        env.add(Clarification(inquiry_id=iid, round_no=round_no,
                              missing_fields=[], status="answered"))
    env.commit()
    run_gap_check(str(iid))
    env.expire_all()
    inq = env.get(Inquiry, iid)
    assert inq.status == "awaiting_clarification"
    n_rounds = len(env.execute(select(Clarification).where(
        Clarification.inquiry_id == iid)).scalars().all())
    assert n_rounds == 2  # no third question was drafted


def test_expiry_marks_unanswered(env):
    iid = gap_inquiry(env)
    c = Clarification(inquiry_id=iid, round_no=1, missing_fields=[],
                      status="sent")
    env.add(c)
    env.commit()
    expire_clarification_job(str(c.id))
    env.expire_all()
    assert env.get(Clarification, c.id).status == "expired"


def test_customer_never_reads_the_grussformel_twice():
    """The draft prompt tells the LLM to end with 'Mit freundlichen
    Grüßen' (and no name — the system appends that); the mailer then
    blindly appended its full signature, closing every clarification
    with the Grußformel twice."""
    from app.mailer import _with_signature

    draft = ("Sehr geehrte Damen und Herren,\n\n"
             "können Sie die Nennweite für Position 1 bestätigen?\n\n"
             "Mit freundlichen Grüßen")
    body = _with_signature(draft)
    assert body.count("Mit freundlichen Grüßen") == 1
    assert body.rstrip().endswith("Ihr Vertriebsteam")

    # a draft without a closing still gets exactly one
    assert _with_signature("Nur Text.").count("Mit freundlichen Grüßen") == 1


def test_outbound_subject_is_bounded_to_the_column(env):
    """'AW: ' + a 998-char inbound subject overflowed outbound_message
    AFTER SMTP had already delivered the mail."""
    from app.models import InboundMessage

    session = SessionLocal()
    inquiry = create_inquiry(session, actor="worker:t",
                             sender_email="long-subject@probe.example")
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK):
        transition(session, inquiry, to, actor="worker:t")
    session.add(InboundMessage(
        inquiry_id=inquiry.id, message_id_header="<long-subj@probe>",
        subject="x" * 998, body_text="b",
        received_at=__import__("datetime").datetime.now(
            __import__("datetime").timezone.utc)))
    clarification = Clarification(
        inquiry_id=inquiry.id, round_no=1, missing_fields=[],
        status="approved", draft_email="Bitte bestätigen.")
    session.add(clarification)
    session.flush()

    try:
        outbound = mailer_mod.send_clarification(session, clarification)
        session.flush()   # would raise StringDataRightTruncation before
        assert len(outbound.subject) <= 998
        assert outbound.subject.startswith("AW: xxx")
        session.rollback()
    finally:
        session.close()


def test_retry_after_a_committed_send_rearms_the_expiry(env, monkeypatch):
    """The expiry was armed only AFTER the send committed. A Redis blip
    there made the job fail; its RQ retry then saw status 'sent', took
    the 'not approved' early return and finished as a SILENT success —
    the clarification stayed 'sent' forever, nothing in the failed
    registry. Re-arming is idempotent (fixed job id, anchored on
    sent_at)."""
    from datetime import datetime, timedelta, timezone

    import app.workers.queue as q
    from app.workers.drafting import send_clarification_job

    armed = []
    monkeypatch.setattr(q, "enqueue_at",
                        lambda stage, when, func, *a, **k:
                        armed.append((when, k.get("job_id"), a)))
    sent_at = datetime(2026, 9, 1, 8, 0, tzinfo=timezone.utc)
    iid = gap_inquiry(env)
    c = Clarification(inquiry_id=iid, round_no=1, missing_fields=[],
                      status="sent", sent_at=sent_at)
    env.add(c)
    env.commit()

    result = send_clarification_job(str(c.id))
    assert "expiry (re)armed" in result
    (when, job_id, args), = armed
    assert job_id == f"expire-clarification-{c.id}"
    assert when == sent_at + timedelta(days=settings.clarification_expiry_days)
    assert len(FakeSMTP.sent) == 0                 # nothing mailed again
