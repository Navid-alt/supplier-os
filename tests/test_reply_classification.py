"""Reply classification in the pipeline (LLM point #3, K2): a HUMAN reply
on a SENT quote gets exactly one schema-gated classify call and a
PROPOSAL event; nothing ever moves the inquiry — the outcome stays a
human click. DB-backed; auto-skips without one. The provider is faked
at app.classify.chat (the same seam every eval-gated task uses)."""

import uuid
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

import app.classify as classify_mod
import app.mailer as mailer_mod
from app.auth import SESSION_COOKIE, make_session_token
from app.classify import ClassifyInvalid
from app.config import settings
from app.intake import ingest_eml
from app.llm import LlmResponse
from app.main import app
from app.models import (
    InboundMessage,
    Inquiry,
    InquiryEvent,
    LlmCall,
    OutboundMessage,
    Position,
)
from app.state_machine import S, create_inquiry, transition
from app.workers import classify as worker
from app.workers.matching import run_matching
from app.workers.pricing import run_pricing

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

pytestmark = pytest.mark.skipif(not DB, reason="no database reachable")

REVIEWER = "chef@example.com"


class FakeSMTP:
    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def starttls(self, context=None): pass
    def login(self, *a): pass
    def send_message(self, msg): pass


class FakeModel:
    """Stands in for the provider: records an llm_call row exactly like
    app.llm.chat does, answers with the configured text."""

    def __init__(self, answer: str):
        self.answer = answer
        self.calls = 0

    def __call__(self, session, *, task, messages, model=None,
                 inquiry_id=None, prompt_version_id=None, max_tokens=None):
        self.calls += 1
        self.seen = messages[-1]["content"]
        self.max_tokens = max_tokens
        row = LlmCall(task=task, inquiry_id=inquiry_id,
                      prompt_version_id=prompt_version_id,
                      response_text=self.answer, success=True)
        session.add(row)
        session.flush()
        return LlmResponse(self.answer, 10, 10, 5, row.id)


@pytest.fixture()
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", REVIEWER)
    monkeypatch.setattr(settings, "smtp_host", "smtp.test.invalid")
    monkeypatch.setattr(settings, "llm_endpoint", "https://llm.invalid/v1")
    monkeypatch.setattr(settings, "llm_api_key", "k")
    monkeypatch.setattr(settings, "llm_model", "kimi-k3")
    monkeypatch.setattr(mailer_mod.smtplib, "SMTP", FakeSMTP)
    import app.workers.queue as q
    enqueued = []
    monkeypatch.setattr(q, "enqueue",
                        lambda *a, **k: enqueued.append(a) or "job")
    monkeypatch.setattr(q, "enqueue_at", lambda *a, **k: None)
    client = TestClient(app)
    client.cookies.set(SESSION_COOKIE, make_session_token(REVIEWER))
    session = SessionLocal()
    yield client, session, enqueued, monkeypatch
    session.rollback()
    session.close()


def _sent_inquiry(client, session):
    inq = create_inquiry(
        session, actor="worker:test",
        sender_email=f"k@{uuid.uuid4().hex[:8]}-cls.example")
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING):
        transition(session, inq, to, actor="worker:test")
    session.add(Position(
        inquiry_id=inq.id, line_no=1, quantity=5, unit="Stk",
        product_family="absperrklappe",
        specs={"dn": 65, "pn": 16, "werkstoff": "GGG40",
               "anschluss": "wafer"}, confidence={}))
    session.commit()
    run_matching(str(inq.id))
    run_pricing(str(inq.id))
    assert client.post(f"/inquiries/{inq.id}/approve").status_code == 200
    return inq.id


def _reply(session, iid, body, *, auto=False):
    out = session.execute(select(OutboundMessage).where(
        OutboundMessage.inquiry_id == iid)).scalars().first()
    msg = EmailMessage()
    msg["From"] = session.execute(
        select(Inquiry.sender_email).where(Inquiry.id == iid)).scalar_one()
    msg["Subject"] = "AW: Angebot"
    msg["Message-ID"] = f"<{uuid.uuid4()}@kunde.example>"
    msg["In-Reply-To"] = out.message_id_header
    if auto:
        msg["Auto-Submitted"] = "auto-replied"
    msg.set_content(body)
    result = ingest_eml(session, msg.as_bytes())
    session.commit()
    assert result.status == "attached"
    return result


def _message_id(session, header):
    return session.execute(select(InboundMessage.id).where(
        InboundMessage.message_id_header == header)).scalar_one()


def _proposals(session, iid):
    session.expire_all()
    return [e for e in session.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == iid)).scalars()
        if (e.detail or {}).get("reply_classification")]


def test_reply_on_sent_quote_yields_one_proposal_never_a_transition(env):
    client, session, enqueued, mp = env
    iid = _sent_inquiry(client, session)
    result = _reply(session, iid, "Hiermit bestellen wir wie angeboten.")

    assert worker.enqueue_reply_classification(result.message_id)
    (stage, func, message_id), = [e for e in enqueued
                                  if e[1] is worker.classify_reply_job]
    assert stage == "followup"

    model = FakeModel('{"label": "won", "confidence": 0.94, '
                      '"evidence_quote": "Hiermit bestellen wir"}')
    mp.setattr(classify_mod, "chat", model)
    worker.classify_reply_job(message_id)
    # the task's own cap, not the global 8000-token reservation
    assert model.max_tokens == settings.classify_max_output_tokens

    (event,) = _proposals(session, iid)
    entry = event.detail["reply_classification"]
    assert entry["label"] == "won" and entry["proposal"] == "won"
    # the customer's words never enter the append-only event row
    assert "evidence_quote" not in entry
    assert entry["prompt"] == "classify/kimi-k3/v1"
    assert event.actor == "worker:classify"
    assert event.from_state == event.to_state == "sent"
    # the human decides: the inquiry did NOT move
    assert session.get(Inquiry, iid).status == "sent"
    # the llm_call row is committed and linked to the inquiry
    call = session.get(LlmCall, uuid.UUID(entry["llm_call_id"]))
    assert call.task == "classify" and call.inquiry_id == iid


def test_model_sees_the_reply_without_our_quoted_quote(env):
    client, session, _, mp = env
    iid = _sent_inquiry(client, session)
    result = _reply(session, iid,
                    "Wir melden uns.\n\n-----Ursprüngliche Nachricht-----\n"
                    "Von: V\nGesendet: heute\nGerne bieten wir an")
    model = FakeModel('{"label": "other", "confidence": 0.9, '
                      '"evidence_quote": "Wir melden uns."}')
    mp.setattr(classify_mod, "chat", model)
    worker.classify_reply_job(
        str(_message_id(session, result.message_id)))
    assert "Wir melden uns." in model.seen
    assert "Gerne bieten" not in model.seen
    (event,) = _proposals(session, iid)
    assert event.detail["reply_classification"]["proposal"] is None


def test_retry_after_commit_writes_nothing_twice(env):
    client, session, _, mp = env
    iid = _sent_inquiry(client, session)
    result = _reply(session, iid, "Der Auftrag geht an einen Mitbewerber.")
    model = FakeModel('{"label": "lost", "confidence": 0.9, '
                      '"evidence_quote": "Auftrag geht an einen '
                      'Mitbewerber"}')
    mp.setattr(classify_mod, "chat", model)
    message_id = str(_message_id(session, result.message_id))
    worker.classify_reply_job(message_id)
    worker.classify_reply_job(message_id)
    assert model.calls == 1                  # no second LLM spend either
    assert len(_proposals(session, iid)) == 1
    # and the dispatcher no longer enqueues it
    assert worker.enqueue_reply_classification(result.message_id) is None


def test_low_confidence_proposes_unklar(env):
    client, session, _, mp = env
    iid = _sent_inquiry(client, session)
    result = _reply(session, iid, "Passt vielleicht, melden uns.")
    mp.setattr(classify_mod, "chat", FakeModel(
        '{"label": "won", "confidence": 0.6, '
        '"evidence_quote": "Passt vielleicht"}'))
    worker.classify_reply_job(str(_message_id(session, result.message_id)))
    (event,) = _proposals(session, iid)
    assert event.detail["reply_classification"]["proposal"] == "unklar"


def test_invalid_answer_fails_visibly_and_keeps_the_llm_call(env):
    client, session, _, mp = env
    iid = _sent_inquiry(client, session)
    result = _reply(session, iid, "Wir bestellen.")
    mp.setattr(classify_mod, "chat", FakeModel(
        '{"label": "won", "confidence": 0.9, '
        '"evidence_quote": "Bestellung erteilt"}'))    # not verbatim
    with pytest.raises(ClassifyInvalid):
        worker.classify_reply_job(
            str(_message_id(session, result.message_id)))
    assert _proposals(session, iid) == []
    session.expire_all()
    failed = session.execute(select(LlmCall).where(
        LlmCall.inquiry_id == iid, LlmCall.task == "classify")
    ).scalars().all()
    assert len(failed) == 1 and failed[0].success is False
    assert "verbatim" in failed[0].error


def test_robot_reply_is_never_classified(env):
    client, session, enqueued, mp = env
    iid = _sent_inquiry(client, session)
    result = _reply(session, iid, "Ich bin nicht im Büro.", auto=True)
    assert worker.enqueue_reply_classification(result.message_id) is None
    model = FakeModel("{}")
    mp.setattr(classify_mod, "chat", model)
    out = worker.classify_reply_job(
        str(_message_id(session, result.message_id)))
    assert "skipped" in out and model.calls == 0


def test_decided_inquiry_is_not_classified(env):
    client, session, _, mp = env
    iid = _sent_inquiry(client, session)
    result = _reply(session, iid, "Wir bestellen.")
    assert client.post(f"/inquiries/{iid}/outcome",
                       json={"outcome": "won"}).status_code == 200
    model = FakeModel("{}")
    mp.setattr(classify_mod, "chat", model)
    out = worker.classify_reply_job(
        str(_message_id(session, result.message_id)))
    assert "skipped" in out and model.calls == 0


def test_dormant_without_llm_configuration(env):
    client, session, _, mp = env
    iid = _sent_inquiry(client, session)
    result = _reply(session, iid, "Wir bestellen.")
    mp.setattr(settings, "llm_api_key", "")
    assert worker.enqueue_reply_classification(result.message_id) is None


def test_sweep_finds_unclassified_replies_only(env):
    client, session, _, mp = env
    iid = _sent_inquiry(client, session)
    result = _reply(session, iid, "Wir bestellen.")
    message_id = _message_id(session, result.message_id)
    session.expire_all()
    assert message_id in {m.id for m in worker.pending_messages(session)}
    mp.setattr(classify_mod, "chat", FakeModel(
        '{"label": "won", "confidence": 0.9, '
        '"evidence_quote": "Wir bestellen."}'))
    worker.classify_reply_job(str(message_id))
    session.expire_all()
    assert message_id not in {m.id for m in worker.pending_messages(session)}


def test_reviewer_capture_note_on_a_sent_quote_is_never_classified(env):
    """A reviewer's note on a sent inquiry ('Telefonat mit Kunde: ...')
    rides intake's reply path and gets the same unhandled_reply flag
    (with captured_by). The classifier treated it as the customer's
    reply: an LLM call on staff-written text the pack was never
    qualified on, a 'Kundenantwort' banner, and the reviewer's own note
    feeding the proposal-agreement KPI."""
    client, session, enqueued, mp = env
    iid = _sent_inquiry(client, session)
    model = FakeModel('{"label": "won", "confidence": 0.95, '
                      '"evidence_quote": "bestellt wie angeboten"}')
    mp.setattr(classify_mod, "chat", model)
    calls_before = session.execute(select(LlmCall.id).where(
        LlmCall.inquiry_id == iid)).all()

    r = client.post("/inquiries/capture", data={
        "note": "Telefonat mit Kunde: bestellt wie angeboten.",
        "inquiry_id": str(iid)})
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "attached"
    session.expire_all()
    note = session.execute(select(InboundMessage).where(
        InboundMessage.inquiry_id == iid,
        InboundMessage.channel == "capture")).scalar_one()
    flags = [e for e in session.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == iid)).scalars()
        if (e.detail or {}).get("unhandled_reply")]
    assert flags and flags[-1].detail["captured_by"] == REVIEWER

    assert not [e for e in enqueued if e[1] is worker.classify_reply_job]
    assert note.id not in {m.id for m in worker.pending_messages(session)}
    assert worker.skip_reason(session, session.get(Inquiry, iid), note)
    # even a job that got queued somehow does not call the model
    worker.classify_reply_job(str(note.id))
    assert model.calls == 0
    assert session.execute(select(LlmCall.id).where(
        LlmCall.inquiry_id == iid)).all() == calls_before
    assert _proposals(session, iid) == []


class FakeIMAP:
    """One-message mailbox for poll_intake."""

    def __init__(self, raw: bytes):
        self.raw = raw
        self.seen = False

    def __call__(self, *a, **k):
        return self

    def login(self, *a): pass
    def select(self, *a): pass
    def logout(self): pass

    def search(self, *a):
        return "OK", [b"" if self.seen else b"1"]

    def fetch(self, num, what):
        return "OK", [(b"1", self.raw)]

    def store(self, *a):
        self.seen = True


def _reply_bytes(session, iid, body):
    out = session.execute(select(OutboundMessage).where(
        OutboundMessage.inquiry_id == iid)).scalars().first()
    msg = EmailMessage()
    msg["From"] = session.execute(
        select(Inquiry.sender_email).where(Inquiry.id == iid)).scalar_one()
    msg["Subject"] = "AW: Angebot"
    msg["Message-ID"] = f"<{uuid.uuid4()}@kunde.example>"
    msg["In-Reply-To"] = out.message_id_header
    msg.set_content(body)
    return msg.as_bytes()


def test_intake_poller_enqueues_one_classification(env):
    """The production path: IMAP poll -> ingest -> commit -> enqueue.
    A redelivery of the same mail (crash before \\Seen) re-arms only
    while the reply is still unclassified."""
    import app.workers.intake as intake_worker

    client, session, enqueued, mp = env
    iid = _sent_inquiry(client, session)
    fake = FakeIMAP(_reply_bytes(session, iid, "Wir bestellen."))
    mp.setattr(settings, "imap_host", "imap.test.invalid")
    mp.setattr(intake_worker.imaplib, "IMAP4_SSL", fake)
    mp.setattr(intake_worker, "_reschedule", lambda: None)

    intake_worker.poll_intake()
    jobs = [e for e in enqueued if e[1] is worker.classify_reply_job]
    assert len(jobs) == 1

    fake.seen = False                          # redelivered, unclassified
    intake_worker.poll_intake()
    jobs = [e for e in enqueued if e[1] is worker.classify_reply_job]
    assert len(jobs) == 2                      # re-armed (job is idempotent)

    mp.setattr(classify_mod, "chat", FakeModel(
        '{"label": "won", "confidence": 0.9, '
        '"evidence_quote": "Wir bestellen."}'))
    worker.classify_reply_job(jobs[0][2])
    fake.seen = False                          # redelivered, classified
    intake_worker.poll_intake()
    assert len([e for e in enqueued
                if e[1] is worker.classify_reply_job]) == 2


def test_classification_never_moves_an_inquiry():
    """Graph property: the classify worker has no path to the state
    machine — an outcome is a human edge, never a model's."""
    import inspect

    source = inspect.getsource(worker)
    assert "state_machine" not in source
    assert "transition(" not in source


def test_proposal_reaches_the_review_ui_endpoints(env):
    client, session, _, mp = env
    iid = _sent_inquiry(client, session)
    result = _reply(session, iid, "Wir bestellen.")
    mp.setattr(classify_mod, "chat", FakeModel(
        '{"label": "won", "confidence": 0.9, '
        '"evidence_quote": "Wir bestellen."}'))
    worker.classify_reply_job(str(_message_id(session, result.message_id)))
    bundle = client.get(f"/inquiries/{iid}/review").json()
    entries = [e["detail"]["reply_classification"] for e in bundle["events"]
               if (e["detail"] or {}).get("reply_classification")]
    assert entries and entries[0]["proposal"] == "won"
    r = client.get(f"/inquiries/{iid}/reply-proposal")
    assert r.status_code == 200
    latest = r.json()["latest"]
    assert latest["proposal"] == "won" and latest["label"] == "won"
    assert latest["evidence_quote"] == "Wir bestellen."
    assert r.json()["status"] == "sent"
    assert TestClient(app).get(
        f"/inquiries/{iid}/reply-proposal").status_code == 401
    assert client.get(f"/inquiries/{uuid.uuid4()}/reply-proposal"
                      ).status_code == 404


def test_scrubbed_call_takes_the_evidence_quote_with_it(env):
    """DSGVO: the retention scrub / Art.-17 purge blank llm_call
    response_text; the proposal keeps its label, the quote is gone."""
    from app.classify import reply_proposals
    from app.redaction import purge_inquiry

    client, session, _, mp = env
    iid = _sent_inquiry(client, session)
    result = _reply(session, iid, "Wir bestellen bei Herrn Maier.")
    mp.setattr(classify_mod, "chat", FakeModel(
        '{"label": "won", "confidence": 0.9, '
        '"evidence_quote": "Wir bestellen bei Herrn Maier."}'))
    worker.classify_reply_job(str(_message_id(session, result.message_id)))
    session.expire_all()
    purge_inquiry(session, iid)
    session.commit()
    (proposal,) = reply_proposals(session, iid)
    assert proposal["label"] == "won" and proposal["redacted"]
    assert proposal["evidence_quote"] is None
    for event in session.execute(select(InquiryEvent).where(
            InquiryEvent.inquiry_id == iid)).scalars():
        assert "Maier" not in str(event.detail)
