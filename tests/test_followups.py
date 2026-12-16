"""Follow-up chain guarantees: armed on quote send with the configured
cadence, drafts render from templates (no LLM), every touch passes the
human gate, and the chain dies the moment the customer speaks or the deal
decides. DB-backed; auto-skips without one."""

import uuid
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

import app.mailer as mailer_mod
from app.auth import SESSION_COOKIE, make_session_token
from app.config import settings
from app.followups import CUSTOMER_TEMPLATES, customer_touch_count
from app.intake import ingest_eml
from app.main import app
from app.models import FollowUp, Inquiry, OutboundMessage, Position, Quote
from app.state_machine import S, create_inquiry, transition
from app.workers.followup import draft_followup_job, send_followup_job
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
    sent = []

    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def starttls(self, context=None): pass
    def login(self, *a): pass
    def send_message(self, msg): FakeSMTP.sent.append(msg)


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", REVIEWER)
    monkeypatch.setattr(settings, "smtp_host", "smtp.test.invalid")
    monkeypatch.setattr(mailer_mod.smtplib, "SMTP", FakeSMTP)
    import app.workers.queue as q
    monkeypatch.setattr(q, "enqueue", lambda *a, **k: None)
    monkeypatch.setattr(q, "enqueue_at", lambda *a, **k: None)
    FakeSMTP.sent = []
    c = TestClient(app)
    c.cookies.set(SESSION_COOKIE, make_session_token(REVIEWER))
    return c


@pytest.fixture()
def session():
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


def sent_inquiry(client, session):
    inq = create_inquiry(
        session, actor="worker:test",
        sender_email=f"f@{uuid.uuid4().hex[:8]}-fup.example")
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


def followups_of(session, iid):
    quote_ids = [q.id for q in session.execute(select(Quote).where(
        Quote.inquiry_id == iid)).scalars()]
    return session.execute(
        select(FollowUp).where(FollowUp.quote_id.in_(quote_ids))
        .order_by(FollowUp.touch_no)).scalars().all()


def first_customer_touch(session, iid):
    return next(f for f in followups_of(session, iid)
                if f.kind == "customer")


def test_send_arms_the_cadence(client, session):
    iid = sent_inquiry(client, session)
    touches = followups_of(session, iid)
    assert [f.touch_no for f in touches] == [1, 2, 3, 4]
    # default cadence: D3 internal, D5+D12 customer, D20 internal escalation
    assert [f.kind for f in touches] == [
        "reminder", "customer", "customer", "escalation"]
    assert all(f.status == "scheduled" for f in touches)
    gaps = [(touches[i].due_at - touches[0].due_at).days
            for i in range(len(touches))]
    assert gaps == [0, 2, 9, 17]  # 3/5/12/20 relative to +3


def test_draft_render_and_human_gate_and_send(client, session):
    iid = sent_inquiry(client, session)
    touch = first_customer_touch(session, iid)

    draft_followup_job(str(touch.id))
    session.expire_all()
    touch = session.get(FollowUp, touch.id)
    assert touch.status == "drafted"
    assert "nachfragen" in touch.draft_email  # template 1 rendered

    # sending without approval does nothing (the gate)
    n_sent_before = len(FakeSMTP.sent)
    send_followup_job(str(touch.id))
    assert len(FakeSMTP.sent) == n_sent_before

    # unauthenticated approval refused
    unauth = TestClient(app)
    assert unauth.post(f"/followups/{touch.id}/approve").status_code == 401
    # one click by the reviewer
    r = client.post(f"/followups/{touch.id}/approve")
    assert r.status_code == 200
    send_followup_job(str(touch.id))
    session.expire_all()
    touch = session.get(FollowUp, touch.id)
    assert touch.status == "sent" and touch.sent_at is not None
    assert len(FakeSMTP.sent) == n_sent_before + 1
    # threaded outbound row exists
    outbound = session.execute(select(OutboundMessage).where(
        OutboundMessage.inquiry_id == iid)).scalars().all()
    assert len(outbound) == 2  # quote mail + follow-up


def test_reply_kills_pending_chain(client, session):
    iid = sent_inquiry(client, session)
    out = session.execute(select(OutboundMessage).where(
        OutboundMessage.inquiry_id == iid)).scalars().first()
    reply = EmailMessage()
    reply["From"] = session.execute(
        select(Inquiry.sender_email).where(Inquiry.id == iid)).scalar_one()
    reply["Subject"] = "AW: Angebot"
    reply["Message-ID"] = f"<{uuid.uuid4()}@kunde.example>"
    reply["In-Reply-To"] = out.message_id_header
    reply.set_content("Wir bestellen. Danke!")
    result = ingest_eml(session, reply.as_bytes())
    session.commit()
    assert result.status == "attached"
    touches = followups_of(session, iid)
    assert all(f.status == "cancelled" for f in touches)
    # the reason is shown verbatim in the German UI ("entfallen (…)")
    assert all(f.outcome == "Kunde hat geantwortet" for f in touches)


def test_bounce_does_not_count_as_customer_reply(client, session):
    """A delivery-failure bounce carries our Message-ID and routes home —
    but a robot must never mark a question answered or kill a follow-up
    chain."""
    iid = sent_inquiry(client, session)
    out = session.execute(select(OutboundMessage).where(
        OutboundMessage.inquiry_id == iid)).scalars().first()
    bounce = EmailMessage()
    bounce["From"] = "Mail Delivery System <MAILER-DAEMON@mx.gmx.net>"
    bounce["Subject"] = "Mail delivery failed"
    bounce["Auto-Submitted"] = "auto-replied"
    bounce["Message-ID"] = f"<{uuid.uuid4()}@mx.gmx.net>"
    bounce["In-Reply-To"] = out.message_id_header
    bounce.set_content("Undeliverable: user unknown")
    result = ingest_eml(session, bounce.as_bytes())
    session.commit()
    assert result.status == "attached"      # archived on the inquiry
    assert not result.resumed               # but nothing resumed
    session.expire_all()
    assert session.get(Inquiry, iid).status == "sent"
    touches = followups_of(session, iid)
    assert all(f.status == "scheduled" for f in touches)  # chain alive


def test_outcome_kills_pending_chain(client, session):
    iid = sent_inquiry(client, session)
    client.post(f"/inquiries/{iid}/outcome", json={"outcome": "won"})
    touches = followups_of(session, iid)
    assert all(f.status == "cancelled" for f in touches)
    assert all(f.outcome == "Auftrag gewonnen" for f in touches)


def test_cancel_reasons_are_german_in_the_review_bundle(client, session):
    """The follow-up card prints the outcome after the status ("entfallen
    (…)"). The chain used to die with machine codes — 'reply_received',
    'lost', 'inquiry won' — shown verbatim in the German UI."""
    iid = sent_inquiry(client, session)
    client.post(f"/inquiries/{iid}/outcome",
                json={"outcome": "lost", "loss_reason": "preis"})
    bundle = client.get(f"/inquiries/{iid}/review").json()
    outcomes = {f["outcome"] for f in bundle["followups"]}
    assert outcomes == {"Auftrag verloren"}


def test_dead_chain_reason_is_german(client, session):
    """The worker's own dead-chain branch wrote f'inquiry {status}'."""
    iid = sent_inquiry(client, session)
    touch = followups_of(session, iid)[1]
    inquiry = session.get(Inquiry, iid)
    transition(session, inquiry, S.WON, actor=REVIEWER)
    session.commit()
    draft_followup_job(str(touch.id))
    session.expire_all()
    touch = session.get(FollowUp, touch.id)
    assert touch.status == "cancelled"
    assert touch.outcome == "Auftrag gewonnen"


def test_legacy_outcome_codes_are_translated_for_display():
    """Rows cancelled before the reasons became German still carry the
    machine codes; the bundle shows them in German too."""
    from app.followups import outcome_label
    assert outcome_label("reply_received") == "Kunde hat geantwortet"
    assert outcome_label("lost") == "Auftrag verloren"
    assert outcome_label("inquiry won") == "Auftrag gewonnen"
    assert outcome_label("inquiry in_review") == (
        "Anfrage nicht mehr versendet (Zur Prüfung)")
    assert outcome_label("approved by chef@example.com") == (
        "freigegeben: chef@example.com")
    assert outcome_label("erledigt: chef@example.com") == (
        "erledigt: chef@example.com")
    assert outcome_label(None) is None


def test_dead_chain_not_drafted(client, session):
    """A touch whose day arrives after the inquiry left `sent` cancels
    itself instead of drafting."""
    iid = sent_inquiry(client, session)
    touch = followups_of(session, iid)[2]
    client.post(f"/inquiries/{iid}/outcome",
                json={"outcome": "lost", "loss_reason": "preis"})
    session.expire_all()
    if session.get(FollowUp, touch.id).status == "cancelled":
        return  # already killed by outcome — also correct
    draft_followup_job(str(touch.id))
    session.expire_all()
    assert session.get(FollowUp, touch.id).status == "cancelled"


def test_draft_is_editable_with_correction_before_approval(client, session):
    """The human gate is decline/EDIT/send, not a yes/no valve. Edits are
    corrected like every other human touch."""
    from sqlalchemy import select as sa_select

    from app.models import Correction

    iid = sent_inquiry(client, session)
    touch = first_customer_touch(session, iid)
    draft_followup_job(str(touch.id))

    new_text = ("Sehr geehrte Damen und Herren,\n\nwie am Telefon "
                "besprochen: unser Angebot bleibt bis Monatsende gültig.")
    r = client.patch(f"/followups/{touch.id}", json={"draft": new_text})
    assert r.status_code == 200
    session.expire_all()
    touch = session.get(FollowUp, touch.id)
    assert touch.draft_email == new_text and touch.status == "drafted"
    (corr,) = [c for c in session.execute(sa_select(Correction).where(
        Correction.inquiry_id == iid)).scalars()
        if c.entity == "followup"]
    assert corr.field == "draft_email" and corr.actor == REVIEWER
    # sent touches are immutable
    client.post(f"/followups/{touch.id}/approve")
    send_followup_job(str(touch.id))
    assert client.patch(f"/followups/{touch.id}",
                        json={"draft": "x"}).status_code == 409


def test_all_templates_reference_the_quote():
    # one set per customer language, the same ordinals in each
    assert set(CUSTOMER_TEMPLATES) == {"de", "en"}
    assert list(CUSTOMER_TEMPLATES["en"]) == list(CUSTOMER_TEMPLATES["de"])
    for lang, word in (("de", "Angebot"), ("en", "quotation")):
        for template in CUSTOMER_TEMPLATES[lang].values():
            assert "{datum}" in template
            assert word in template
            # the retired D20 'closing the file' mail must not come back
            assert "Nachverfolgung" not in template


def test_retry_after_a_failed_commit_never_sends_twice(client, session,
                                                       monkeypatch):
    """SMTP is not transactional. The mail used to go out BEFORE the
    status commit, so any failure in between left the touch at 'approved'
    and RQ's retry put a second identical nudge in the customer's inbox."""
    import app.workers.followup as worker
    iid = sent_inquiry(client, session)
    touch = first_customer_touch(session, iid)
    draft_followup_job(str(touch.id))
    client.post(f"/followups/{touch.id}/approve")
    before = len(FakeSMTP.sent)

    # the mail leaves, then the bookkeeping commit fails
    real_send = worker.send_quote_email
    state = {"calls": 0}

    def exploding_send(*args, **kwargs):
        state["calls"] += 1
        real_send(*args, **kwargs)
        raise RuntimeError("connection dropped after delivery")

    monkeypatch.setattr(worker, "send_quote_email", exploding_send)
    with pytest.raises(RuntimeError):
        send_followup_job(str(touch.id))
    assert state["calls"] == 1
    assert len(FakeSMTP.sent) == before + 1

    # RQ retries the job: it must NOT deliver a second copy
    monkeypatch.setattr(worker, "send_quote_email", real_send)
    with pytest.raises(worker.UnresolvedSend):
        send_followup_job(str(touch.id))
    assert len(FakeSMTP.sent) == before + 1

    session.expire_all()
    assert session.get(FollowUp, touch.id).status == "sending"


def test_approval_records_a_real_reviewer_address(client, session,
                                                  monkeypatch):
    """follow_up.outcome was varchar(32): 'approved by chef@example.com'
    (28) fit, so the suite passed, while an ordinary real-world address
    ('approved by vorname.nachname@outlook.com' = 40) raised
    StringDataRightTruncation on every real approval."""
    long_reviewer = "vorname.nachname@outlook.com"
    monkeypatch.setattr(settings, "reviewer_emails", long_reviewer)
    client.cookies.set(SESSION_COOKIE, make_session_token(long_reviewer))

    iid = sent_inquiry(client, session)
    touch = first_customer_touch(session, iid)
    draft_followup_job(str(touch.id))

    assert client.post(f"/followups/{touch.id}/approve").status_code == 200
    session.expire_all()
    assert session.get(FollowUp, touch.id).outcome.endswith(long_reviewer)


def test_cadence_never_exceeds_the_written_templates(monkeypatch, session):
    """render_draft used to fall back to the first template, so a cadence
    longer than the template set replayed the FIRST nudge. Customer
    touches beyond the written texts — and days without a kind — are
    dropped, never improvised."""
    from decimal import Decimal

    from app.config import settings as cfg
    from app.followups import schedule_followups
    from app.models import Quote
    from app.state_machine import create_inquiry

    monkeypatch.setattr(cfg, "followup_cadence_days", "3,5,12,20,30,45")
    monkeypatch.setattr(cfg, "followup_cadence_kinds",
                        "customer,customer,customer,customer,escalation")
    inq = create_inquiry(session, actor="worker:t",
                         sender_email=f"c@{uuid.uuid4().hex[:6]}.example")
    quote = Quote(inquiry_id=inq.id, version=1, total_net=Decimal("1.00"))
    session.add(quote)
    session.flush()

    touches = schedule_followups(session, quote)
    kinds = [t.kind for t in touches]
    assert kinds.count("customer") == customer_touch_count()
    assert kinds == ["customer"] * customer_touch_count() + ["escalation"]
    assert [t.touch_no for t in touches] == list(range(1, len(touches) + 1))
    session.rollback()
