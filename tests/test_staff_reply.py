"""Staff mail loop: internal notifications (D3 reminder / D20 escalation,
magic links) leave the intake mailbox WITHOUT an outbound_message row, so
a staff member answering one used to reach intake as a brand-new customer
inquiry. Internal mails now carry a tagged Message-ID; intake records a
reply to one (or further down its thread) as an inbound row with channel
'staff_reply' and NO inquiry — flagged and listed, never dropped, never
routed into a customer conversation. DB parts auto-skip without a DB."""

import uuid
from email.message import EmailMessage

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

import app.mailer as mailer_mod
from app.auth import SESSION_COOKIE, make_session_token
from app.config import settings
from app.intake import ingest_eml
from app.models import STAFF_REPLY_CHANNEL, InboundMessage, Inquiry

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

needs_db = pytest.mark.skipif(not DB, reason="no database reachable")
REVIEWER = "vertrieb@example.com"


class FakeSMTP:
    sent = []

    def __init__(self, *a, **k): pass
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def starttls(self, context=None): pass
    def login(self, *a): pass
    def send_message(self, msg): FakeSMTP.sent.append(msg)


@pytest.fixture()
def smtp(monkeypatch, tmp_path):
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    monkeypatch.setattr(settings, "smtp_host", "smtp.test.invalid")
    monkeypatch.setattr(settings, "imap_user", "anfragen@firma.example")
    monkeypatch.setattr(settings, "reviewer_emails", REVIEWER)
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(mailer_mod.smtplib, "SMTP", FakeSMTP)
    FakeSMTP.sent = []
    return FakeSMTP


def test_internal_mails_carry_a_tagged_message_id(smtp):
    mailer_mod.send_internal_email(REVIEWER, "Nachfassen fällig", "Text")
    mailer_mod.send_magic_link(REVIEWER, "https://x.example/auth/callback")
    customer = mailer_mod._deliver("kunde@kunde.example", "Angebot", "Text")
    internal, magic = smtp.sent[0], smtp.sent[1]
    assert mailer_mod.is_internal_message_id(internal["Message-ID"])
    assert mailer_mod.is_internal_message_id(magic["Message-ID"])
    assert not mailer_mod.is_internal_message_id(customer["Message-ID"])
    assert not mailer_mod.is_internal_message_id(None)


def _reply(to_message_id: str, sender: str = REVIEWER,
           references: str | None = None) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = "anfragen@firma.example"
    msg["Subject"] = "AW: Nachfassen fällig"
    msg["Message-ID"] = f"<{uuid.uuid4()}@staff.example>"
    msg["In-Reply-To"] = to_message_id
    msg["References"] = references or to_message_id
    msg.set_content("Habe den Kunden angerufen, er bestellt nächste Woche.")
    return msg.as_bytes()


@needs_db
def test_staff_reply_is_recorded_without_an_inquiry(smtp, monkeypatch):
    import app.workers.queue as q
    from app.workers.intake import dispatch
    enqueued = []
    monkeypatch.setattr(q, "enqueue", lambda *a, **k: enqueued.append(a))

    mailer_mod.send_internal_email(REVIEWER, "Nachfassen fällig", "Text")
    notification_id = smtp.sent[0]["Message-ID"]
    session = SessionLocal()
    try:
        before = session.execute(
            select(func.count()).select_from(Inquiry)).scalar_one()
        result = ingest_eml(session, _reply(notification_id))
        session.commit()
        assert result.status == "staff_reply"
        assert result.inquiry_id is None
        assert dispatch(result) is None and enqueued == []
        row = session.execute(select(InboundMessage).where(
            InboundMessage.message_id_header == result.message_id)
        ).scalars().one()
        assert row.channel == STAFF_REPLY_CHANNEL and row.inquiry_id is None
        assert "angerufen" in row.body_text           # recorded, not dropped
        assert session.execute(
            select(func.count()).select_from(Inquiry)).scalar_one() == before

        # redelivery of the same mail: idempotent, nothing downstream
        duplicate = ingest_eml(session, _raw_again(row))
        assert duplicate.status == "duplicate"
        assert duplicate.inquiry_id is None and dispatch(duplicate) is None
        session.rollback()

        # a reply further down that staff thread stays a staff reply, even
        # when it only references the recorded staff reply
        deeper = ingest_eml(session, _reply(result.message_id))
        session.commit()
        assert deeper.status == "staff_reply"
        assert session.execute(
            select(func.count()).select_from(Inquiry)).scalar_one() == before

        # visible to a reviewer, not to the world
        from app.main import app as api
        client = TestClient(api)
        client.cookies.set(SESSION_COOKIE, make_session_token(REVIEWER))
        listed = client.get("/ops/staff-replies").json()
        assert any(item["id"] == str(row.id)
                   and item["sender_email"] == REVIEWER
                   and item["own_mail"] is False for item in listed)
        assert TestClient(api).get("/ops/staff-replies").status_code == 401
    finally:
        session.rollback()
        session.close()


def _raw_again(row) -> bytes:
    msg = EmailMessage()
    msg["From"] = REVIEWER
    msg["Subject"] = "AW: Nachfassen fällig"
    msg["Message-ID"] = row.message_id_header
    msg["In-Reply-To"] = row.in_reply_to_header
    msg.set_content("nochmal zugestellt")
    return msg.as_bytes()


@needs_db
def test_our_own_notification_back_in_the_inbox_is_no_inquiry(smtp,
                                                               monkeypatch):
    """A staff address that feeds the intake mailbox (here the intake
    address itself as reviewer and escalation address) got every magic
    link / D3 / D20 notice back as a NEW customer inquiry: the live login
    token on every reviewer's review page, an LLM extraction per notice.
    It is no reply, so only its own tagged Message-ID shows it is ours."""
    import app.workers.queue as q
    from app.workers.intake import dispatch
    enqueued = []
    monkeypatch.setattr(q, "enqueue", lambda *a, **k: enqueued.append(a))
    intake = "anfragen@firma.example"
    monkeypatch.setattr(settings, "reviewer_emails", f"{REVIEWER},{intake}")
    monkeypatch.setattr(settings, "escalation_email", intake)
    secret = f"tok-{uuid.uuid4().hex}"
    mailer_mod.send_magic_link(
        intake, f"https://x.example/auth/callback?token={secret}")
    mailer_mod.send_internal_email(intake, "Nachfassen fällig", "Text")
    mailer_mod.send_internal_email(intake, "Eskalation", "Text")
    session = SessionLocal()
    try:
        before = session.execute(
            select(func.count()).select_from(Inquiry)).scalar_one()
        rows = []
        for sent in smtp.sent:
            result = ingest_eml(session, sent.as_bytes())
            session.commit()
            assert result.status == "own_mail", result
            assert result.inquiry_id is None and dispatch(result) is None
            rows.append(session.execute(select(InboundMessage).where(
                InboundMessage.message_id_header == result.message_id)
            ).scalars().one())
        assert enqueued == []                    # no parsing, no LLM call
        assert session.execute(
            select(func.count()).select_from(Inquiry)).scalar_one() == before
        assert not session.execute(select(InboundMessage.id).where(
            InboundMessage.inquiry_id.is_not(None),
            InboundMessage.body_text.contains(secret))).first()
        assert all(r.channel == STAFF_REPLY_CHANNEL and r.inquiry_id is None
                   for r in rows)

        # redelivery (a second poll of the same mail): idempotent
        again = ingest_eml(session, smtp.sent[0].as_bytes())
        assert again.status == "duplicate" and again.inquiry_id is None
        session.rollback()

        from app.main import app as api
        client = TestClient(api)
        client.cookies.set(SESSION_COOKIE, make_session_token(REVIEWER))
        listed = {item["id"]: item
                  for item in client.get("/ops/staff-replies").json()}
        assert all(listed[str(r.id)]["own_mail"] for r in rows)
    finally:
        session.rollback()
        session.close()


@needs_db
def test_the_database_refuses_an_inquiry_less_customer_message():
    """Only staff replies may live without an inquiry (CHECK)."""
    from sqlalchemy.exc import IntegrityError
    session = SessionLocal()
    try:
        session.add(InboundMessage(channel="email", sender_email="k@x.example",
                                   message_id_header=f"<{uuid.uuid4()}@x>"))
        with pytest.raises(IntegrityError):
            session.flush()
    finally:
        session.rollback()
        session.close()


@needs_db
def test_customer_replies_still_route_to_their_inquiry(smtp):
    """The tag is the only signal: an ordinary reply (to the customer's
    own first mail) attaches to its inquiry as before."""
    session = SessionLocal()
    try:
        first = EmailMessage()
        first["From"] = f"k-{uuid.uuid4().hex[:6]}@kunde-staff.example"
        first["Subject"] = "Anfrage"
        first["Message-ID"] = f"<{uuid.uuid4()}@kunde-staff.example>"
        first.set_content("10 Klappen DN80")
        created = ingest_eml(session, first.as_bytes())
        session.commit()
        reply = _reply(first["Message-ID"], sender=first["From"])
        attached = ingest_eml(session, reply)
        session.commit()
        assert attached.status == "attached"
        assert attached.inquiry_id == created.inquiry_id
    finally:
        session.rollback()
        session.close()


def test_internal_message_ids_name_their_inquiry(smtp):
    inquiry_id = uuid.uuid4()
    mailer_mod.send_internal_email(REVIEWER, "Nachfassen fällig", "Text",
                                   inquiry_id=inquiry_id)
    mailer_mod.send_internal_email(REVIEWER, "Nachfassen fällig", "Text")
    tagged, plain = (m["Message-ID"] for m in smtp.sent)
    assert mailer_mod.is_internal_message_id(tagged)
    assert mailer_mod.internal_message_inquiry(tagged) == inquiry_id
    assert mailer_mod.is_internal_message_id(plain)
    assert mailer_mod.internal_message_inquiry(plain) is None
    assert mailer_mod.internal_message_inquiry(
        f"<1.2.i{inquiry_id.hex}@kunde.example>") is None     # not ours
    assert mailer_mod.internal_message_inquiry(None) is None


def _quoting(parent_id: str, subject: str, body: str,
             references: str | None = None) -> bytes:
    msg = EmailMessage()
    msg["From"] = REVIEWER
    msg["To"] = "anfragen@firma.example"
    msg["Subject"] = subject
    msg["Message-ID"] = f"<{uuid.uuid4()}@staff.example>"
    msg["In-Reply-To"] = parent_id
    msg["References"] = references or parent_id
    msg.set_content(body)
    return msg.as_bytes()


@needs_db
def test_art17_purge_reaches_the_staff_replies_about_the_inquiry(
        smtp, monkeypatch):
    """A D3 notice names the customer ('Nachfassen fällig: Angebot an
    max@kunde'); a staff member's reply quotes it and is stored WITHOUT
    an inquiry. purge_inquiry selected only inquiry_id rows, so the
    reply's subject, body and raw .eml kept the address while the purge
    reported success. The notice's Message-ID now names the inquiry,
    intake records what a staff reply is about (inherited down the
    thread, also for the notice itself back in the inbox), and the purge
    scrubs those rows — plus older unlinked ones that quote the address
    or the inquiry id. Another customer's staff reply stays."""
    from app import rawstore
    from app.redaction import purge_inquiry
    from app.state_machine import create_inquiry
    monkeypatch.setattr(settings, "reviewer_emails",
                        f"{REVIEWER},anfragen@firma.example")
    tag = uuid.uuid4().hex[:8]
    customer = f"max-{tag}@kunde-purge.example"
    other = f"eva-{tag}@anders-purge.example"
    session = SessionLocal()
    try:
        inquiry = create_inquiry(session, actor="worker:intake",
                                 sender_email=customer)
        neighbour = create_inquiry(session, actor="worker:intake",
                                   sender_email=other)
        session.commit()
        subject = f"Nachfassen fällig: Angebot an {customer}"
        body = (f"Angebot an {customer} ist offen.\n"
                f"Vorgang: http://localhost:8000/inquiries/{inquiry.id}")
        mailer_mod.send_internal_email(REVIEWER, subject, body,
                                       inquiry_id=inquiry.id)
        mailer_mod.send_internal_email("anfragen@firma.example", subject,
                                       body, inquiry_id=inquiry.id)
        mailer_mod.send_internal_email(REVIEWER, "Nachfassen fällig: "
                                       f"Angebot an {other}",
                                       f"Angebot an {other} ist offen.",
                                       inquiry_id=neighbour.id)
        notice, notice_home, notice_other = (m for m in smtp.sent)
        # a notice sent before ids named their inquiry (no id at all)
        legacy_id = "<1.2.3.sos-intern@firma.example>"

        reply = ingest_eml(session, _quoting(
            notice["Message-ID"], "AW: " + subject,
            "Kunde angerufen.\n> " + body.replace("\n", "\n> ")))
        deeper = ingest_eml(session, _quoting(
            reply.message_id, "AW: AW: Nachfassen", "Danke, erledigt."))
        home = ingest_eml(session, notice_home.as_bytes())
        legacy = ingest_eml(session, _quoting(
            legacy_id, "AW: " + subject, "Rückruf erledigt."))
        unrelated = ingest_eml(session, _quoting(
            notice_other["Message-ID"], "AW: Nachfassen fällig: Angebot "
            f"an {other}", f"> Angebot an {other} ist offen."))
        session.commit()
        assert [r.status for r in (reply, deeper, home, legacy,
                                   unrelated)] == [
            "staff_reply", "staff_reply", "own_mail", "staff_reply",
            "staff_reply"]

        def row(result):
            return session.execute(select(InboundMessage).where(
                InboundMessage.message_id_header == result.message_id)
            ).scalars().one()

        assert [row(r).about_inquiry_id for r in (reply, deeper, home)] \
            == [inquiry.id] * 3
        assert row(legacy).about_inquiry_id is None
        assert row(unrelated).about_inquiry_id == neighbour.id
        assert all(row(r).inquiry_id is None
                   for r in (reply, deeper, home, legacy, unrelated))
        files = {r.message_id: rawstore.resolve(row(r).raw_uri)
                 for r in (reply, deeper, home, legacy, unrelated)}
        assert all(path.exists() for path in files.values())

        stats = purge_inquiry(session, inquiry.id)
        session.commit()
        assert stats["staff_replies"] == 4 and stats["file_failures"] == 0
        session.expire_all()
        for result in (reply, deeper, home, legacy):
            scrubbed = row(result)
            assert scrubbed.redacted_at is not None
            assert scrubbed.subject is None and scrubbed.body_text is None
            assert not files[result.message_id].exists()
        kept = row(unrelated)
        assert kept.redacted_at is None and other in kept.subject
        assert files[unrelated.message_id].exists()
        leftovers = session.execute(select(InboundMessage.id).where(
            InboundMessage.channel == STAFF_REPLY_CHANNEL,
            InboundMessage.redacted_at.is_(None),
            InboundMessage.subject.contains(customer)
            | InboundMessage.body_text.contains(customer))).all()
        assert leftovers == []
    finally:
        session.rollback()
        session.close()
