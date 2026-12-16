"""Mail sink (MAIL_SINK_DIR): every mail the app would hand to SMTP is
written as a complete .eml instead — clarifications, quotes with their
PDF, customer follow-ups, internal D3/D20 mails, magic links — and the
workers cannot tell the difference: 'sending' claim -> sent stays
intact, at-most-once holds, a retry writes no second file. The outbox
API is reviewer-only and never serves a login link; the DSGVO scrub and
the Art.-17 purge cover the sink like raw .eml files. DB parts auto-skip
without a database."""

import email
import email.policy
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

import app.mailer as mailer_mod
from app import mailsink
from app.auth import SESSION_COOKIE, make_session_token
from app.config import settings
from app.main import app

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

db = pytest.mark.skipif(not DB, reason="no database reachable")
REVIEWER = "chef@example.com"


class NoSMTP:
    """Any SMTP contact fails the test."""
    def __init__(self, *a, **k):
        raise AssertionError("SMTP must not be used while the sink is on")


@pytest.fixture()
def sink(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    monkeypatch.setattr(settings, "mail_sink_dir", "outbox")
    monkeypatch.setattr(settings, "smtp_host", "")
    monkeypatch.setattr(settings, "imap_user", "anfragen@firma.example")
    monkeypatch.setattr(settings, "smtp_user", "")
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", REVIEWER)
    monkeypatch.setattr(mailer_mod.smtplib, "SMTP", NoSMTP)
    return tmp_path / "outbox"


def sunk(directory):
    return sorted(p for p in directory.glob("*.eml")) \
        if directory.exists() else []


def parse(path):
    return email.message_from_bytes(path.read_bytes(),
                                    policy=email.policy.default)


@pytest.fixture()
def client(sink):
    c = TestClient(app)
    c.cookies.set(SESSION_COOKIE, make_session_token(REVIEWER))
    return c


# ------------------------------------------------------------ unit

def test_sink_writes_a_complete_eml_instead_of_smtp(sink):
    iid = uuid.uuid4()
    msg = mailer_mod._deliver(
        "kunde@kunde.example", "Ihr Angebot", "Guten Tag",
        in_reply_to="<orig@kunde.example>",
        attachment=("Angebot_v1.pdf", b"%PDF-1.4 demo", "application/pdf"),
        kind="quote", inquiry_id=iid)
    (path,) = sunk(sink)
    stored = parse(path)
    assert stored["Message-ID"] == msg["Message-ID"]
    assert stored["To"] == "kunde@kunde.example"
    assert stored["From"] == "anfragen@firma.example"
    assert stored["Subject"] == "Ihr Angebot"
    assert stored["In-Reply-To"] == "<orig@kunde.example>"
    assert stored["Date"]                      # complete RFC 5322
    assert stored[mailsink.KIND_HEADER] == "quote"
    assert stored[mailsink.INQUIRY_HEADER] == str(iid)
    (attachment,) = list(stored.iter_attachments())
    assert attachment.get_filename() == "Angebot_v1.pdf"
    assert attachment.get_payload(decode=True) == b"%PDF-1.4 demo"
    assert "_quote_" in path.name and path.name.endswith(".eml")


def test_sink_relative_is_under_raw_store_absolute_as_is(sink, tmp_path,
                                                        monkeypatch):
    assert mailsink.sink_dir() == tmp_path / "outbox"
    elsewhere = tmp_path / "anderswo"
    monkeypatch.setattr(settings, "mail_sink_dir", str(elsewhere))
    assert mailsink.sink_dir() == elsewhere
    monkeypatch.setattr(settings, "mail_sink_dir", "")
    assert mailsink.sink_dir() is None and not mailsink.active()


def test_empty_sink_dir_means_smtp(sink, monkeypatch):
    monkeypatch.setattr(settings, "mail_sink_dir", "")
    with pytest.raises(mailer_mod.MailerNotConfigured):
        mailer_mod._deliver("kunde@kunde.example", "x", "y")
    assert sunk(sink) == []


def test_failed_sink_write_leaves_nothing_and_reads_as_not_handed_over(
        sink, monkeypatch):
    def broken(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(mailsink.os, "rename", broken)
    with pytest.raises(mailer_mod.MailerConnectFailed):
        mailer_mod._deliver("kunde@kunde.example", "x", "y", kind="quote")
    assert list(sink.iterdir()) == []          # no .eml, no temp file


def test_login_mail_is_written_but_never_served(sink, client):
    mailer_mod.send_magic_link(REVIEWER, "http://x/auth/callback?token=t")
    (path,) = sunk(sink)
    assert parse(path)[mailsink.KIND_HEADER] == "login"
    assert mailsink.list_mails() == []
    assert mailsink.mail_path(path.name) is None
    assert client.get(f"/ops/outbox/{path.name}").status_code == 404
    assert client.get(f"/ops/outbox/{path.name}/view").status_code == 404


def test_internal_mail_goes_to_the_sink_with_its_tag(sink):
    iid = uuid.uuid4()
    mailer_mod.send_internal_email(REVIEWER, "Nachfassen fällig", "Text",
                                   kind="reminder", inquiry_id=iid)
    (row,) = mailsink.list_mails()
    assert row["kind"] == "reminder" and row["inquiry_id"] == str(iid)
    assert mailer_mod.is_internal_message_id(row["message_id"])


def test_outbox_api_lists_views_and_downloads(sink, client):
    iid = uuid.uuid4()
    mailer_mod._deliver("kunde@kunde.example", "Rückfrage zu DN", "Welche PN?",
                        kind="clarification", inquiry_id=iid)
    mailer_mod._deliver(
        "kunde@kunde.example", "Ihr Angebot", "Anbei unser Angebot.",
        attachment=("Angebot_v1.pdf", b"%PDF-1.4 x", "application/pdf"),
        kind="quote", inquiry_id=iid)
    anonymous = TestClient(app)
    assert anonymous.get("/ops/outbox").status_code == 401

    listing = client.get("/ops/outbox").json()
    assert listing["active"] is True
    newest, older = listing["items"]
    assert (newest["kind"], older["kind"]) == ("quote", "clarification")
    assert newest["subject"] == "Ihr Angebot"
    assert newest["to"] == "kunde@kunde.example"
    assert newest["inquiry_id"] == str(iid)

    view = client.get(f"/ops/outbox/{newest['name']}/view").json()
    assert "Anbei unser Angebot." in view["text"]
    assert view["attachments"] == [{"index": 0, "name": "Angebot_v1.pdf",
                                    "mime": "application/pdf",
                                    "size": len(b"%PDF-1.4 x")}]
    attachment = client.get(
        f"/ops/outbox/{newest['name']}/attachments/0")
    assert attachment.status_code == 200
    assert attachment.content == b"%PDF-1.4 x"
    assert attachment.headers["content-type"] == "application/octet-stream"
    assert "attachment" in attachment.headers["content-disposition"]
    assert client.get(
        f"/ops/outbox/{newest['name']}/attachments/5").status_code == 404

    raw = client.get(f"/ops/outbox/{older['name']}")
    assert raw.status_code == 200
    assert parse_bytes(raw.content)["Subject"] == "Rückfrage zu DN"


def parse_bytes(data):
    return email.message_from_bytes(data, policy=email.policy.default)


def test_outbox_names_cannot_escape_the_sink(sink, client, tmp_path):
    (tmp_path / "secret.eml").write_text("GEHEIM", "utf-8")
    for name in ("..%2Fsecret.eml", "secret.eml", "%2E%2E%5Csecret.eml",
                 "20260101T000000000000Z_quote_..eml"):
        response = client.get(f"/ops/outbox/{name}")
        # 404 from the route, or the SPA shell when a built UI catches
        # a path the route cannot match — never the file
        assert response.status_code in (404, 200)
        assert b"GEHEIM" not in response.content
    for name in ("../secret.eml", "..\\secret.eml", "secret.eml"):
        assert mailsink.mail_path(name) is None
    assert client.get("/ops/outbox/secret.eml").status_code == 404


def test_outbox_reports_inactive_sink(sink, client, monkeypatch):
    monkeypatch.setattr(settings, "mail_sink_dir", "")
    assert client.get("/ops/outbox").json() == {"active": False,
                                                "items": []}


# --------------------------------------------------------- DSGVO

def test_retention_deletes_old_sink_files_only(sink):
    old = datetime.now(timezone.utc) - timedelta(days=800)
    msg = mailer_mod._deliver("kunde@kunde.example", "alt", "x",
                              kind="quote")
    mailsink.write(msg, kind="quote", now=old)       # an 800-day-old copy
    mailer_mod._deliver("kunde@kunde.example", "neu", "y", kind="quote")
    assert len(sunk(sink)) == 3
    deleted, failures = mailsink.purge_older_than(
        datetime.now(timezone.utc) - timedelta(days=700))
    assert (deleted, failures) == (1, 0)
    assert {parse(p)["Subject"] for p in sunk(sink)} == {"alt", "neu"}


def test_purge_inquiry_hits_tagged_and_recorded_message_ids(sink):
    mine, other = uuid.uuid4(), uuid.uuid4()
    mailer_mod._deliver("a@kunde.example", "tagged", "x", kind="quote",
                        inquiry_id=mine)
    untagged = mailer_mod._deliver("a@kunde.example", "untagged", "x",
                                   kind="mail")
    mailer_mod._deliver("b@kunde.example", "fremd", "x", kind="quote",
                        inquiry_id=other)
    deleted, failures = mailsink.purge_inquiry(
        mine, [untagged["Message-ID"]])
    assert (deleted, failures) == (2, 0)
    assert [parse(p)["Subject"] for p in sunk(sink)] == ["fremd"]


# ------------------------------------------------------------ DB flows

@pytest.fixture()
def session():
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


@pytest.fixture()
def no_queue(monkeypatch):
    import app.workers.queue as q
    monkeypatch.setattr(q, "enqueue", lambda *a, **k: None)
    monkeypatch.setattr(q, "enqueue_at", lambda *a, **k: None)


def _approved_clarification(session):
    from app.models import Clarification, Position
    from app.state_machine import S, create_inquiry, transition
    inquiry = create_inquiry(
        session, actor="worker:test",
        sender_email=f"k@{uuid.uuid4().hex[:8]}-sink.example")
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK):
        transition(session, inquiry, to, actor="worker:test")
    session.add(Position(inquiry_id=inquiry.id, line_no=1, quantity=2,
                         unit="Stk", product_family="kugelhahn",
                         specs={"dn": 15}, confidence={}))
    clarification = Clarification(
        inquiry_id=inquiry.id, round_no=1,
        missing_fields=[{"line_no": 1, "field": "pn"}],
        draft_email="Welche Druckstufe benötigen Sie?", status="approved")
    session.add(clarification)
    session.commit()
    return inquiry, clarification


@db
def test_clarification_send_is_at_most_once_through_the_sink(
        sink, session, no_queue, monkeypatch):
    import app.workers.drafting as drafting
    from app.models import Clarification, Inquiry, OutboundMessage
    inquiry, clarification = _approved_clarification(session)

    real = drafting.send_clarification

    def written_then_exploded(*a, **k):
        real(*a, **k)
        raise RuntimeError("commit lost after the handover")

    monkeypatch.setattr(drafting, "send_clarification",
                        written_then_exploded)
    with pytest.raises(RuntimeError):
        drafting.send_clarification_job(str(clarification.id))
    monkeypatch.setattr(drafting, "send_clarification", real)
    with pytest.raises(drafting.UnresolvedSend):
        drafting.send_clarification_job(str(clarification.id))  # RQ retry
    assert len(sunk(sink)) == 1                # no second file

    # a clean run on a fresh round: sent + outbound row = the sunk file
    inquiry2, clarification2 = _approved_clarification(session)
    drafting.send_clarification_job(str(clarification2.id))
    session.expire_all()
    assert session.get(Clarification, clarification2.id).status == "sent"
    assert session.get(Inquiry, inquiry2.id).status == \
        "awaiting_clarification"
    outbound = session.execute(select(OutboundMessage).where(
        OutboundMessage.inquiry_id == inquiry2.id)).scalar_one()
    files = [p for p in sunk(sink)
             if parse(p)[mailsink.INQUIRY_HEADER] == str(inquiry2.id)]
    (path,) = files
    assert parse(path)["Message-ID"] == outbound.message_id_header
    assert parse(path)[mailsink.KIND_HEADER] == "clarification"
    # the job's retry after success writes nothing new
    drafting.send_clarification_job(str(clarification2.id))
    assert len(sunk(sink)) == 2


@db
def test_quote_approval_sinks_the_mail_with_its_pdf(
        sink, client, session, no_queue):
    from app.models import Inquiry
    from tests.test_review_workflow import reviewed_inquiry
    iid = reviewed_inquiry(session)
    response = client.post(f"/inquiries/{iid}/approve")
    assert response.status_code == 200
    session.expire_all()
    assert session.get(Inquiry, iid).status == "sent"
    (path,) = [p for p in sunk(sink)
               if parse(p)[mailsink.INQUIRY_HEADER] == str(iid)]
    stored = parse(path)
    assert stored[mailsink.KIND_HEADER] == "quote"
    assert stored["Message-ID"] == response.json()["message_id"]
    (pdf,) = list(stored.iter_attachments())
    assert pdf.get_content_type() == "application/pdf"
    assert pdf.get_payload(decode=True).startswith(b"%PDF")


@db
def test_followups_customer_and_internal_go_to_the_sink(
        sink, client, session, no_queue):
    from app.models import FollowUp
    from app.workers.followup import draft_followup_job, send_followup_job
    from tests.test_review_workflow import reviewed_inquiry, touch
    iid = reviewed_inquiry(session)
    assert client.post(f"/inquiries/{iid}/approve").status_code == 200

    reminder = touch(session, iid, "reminder")
    draft_followup_job(str(reminder.id))       # SMTP_HOST empty: sink
    session.expire_all()
    assert session.get(FollowUp, reminder.id).status == "due"
    assert session.get(FollowUp, reminder.id).sent_at is not None

    customer = touch(session, iid, "customer")
    draft_followup_job(str(customer.id))
    assert client.post(f"/followups/{customer.id}/approve").status_code \
        == 200
    send_followup_job(str(customer.id))
    session.expire_all()
    assert session.get(FollowUp, customer.id).status == "sent"

    kinds = sorted(parse(p)[mailsink.KIND_HEADER] for p in sunk(sink)
                   if parse(p)[mailsink.INQUIRY_HEADER] == str(iid))
    assert kinds == ["followup", "quote", "reminder"]


@db
def test_art17_purge_removes_the_inquirys_sunk_mail(sink, client, session,
                                                    no_queue):
    from app.redaction import purge_inquiry
    from tests.test_review_workflow import reviewed_inquiry
    iid = reviewed_inquiry(session)
    other = reviewed_inquiry(session)
    assert client.post(f"/inquiries/{iid}/approve").status_code == 200
    assert client.post(f"/inquiries/{other}/approve").status_code == 200
    assert len(sunk(sink)) == 2
    stats = purge_inquiry(session, iid)
    session.commit()
    assert stats["outbox_files"] == 1
    (left,) = sunk(sink)
    assert parse(left)[mailsink.INQUIRY_HEADER] == str(other)


@db
def test_retention_scrub_covers_the_sink(sink, session):
    from app.redaction import retention_scrub
    msg = mailer_mod._deliver("kunde@kunde.example", "neu", "x",
                              kind="quote")
    mailsink.write(msg, kind="quote",
                   now=datetime.now(timezone.utc) - timedelta(days=900))
    stats = retention_scrub(session)
    session.rollback()
    assert stats["outbox_files"] == 1
    assert [parse(p)["Subject"] for p in sunk(sink)] == ["neu"]
