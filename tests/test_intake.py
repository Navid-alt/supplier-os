"""Intake guarantees: idempotency, reply routing, raw archival, customer
matching, and the duplicate-suspicion layers (flag, never suppress).
DB-backed part auto-skips without a database, like test_db_guards."""

import uuid
from email.message import EmailMessage

import pytest
from sqlalchemy import func, select, text

from app.config import settings
from app.intake import (
    content_fingerprint,
    forward_origin,
    ingest_eml,
    normalize_subject,
    parse_eml,
)
from app.models import Customer, InboundMessage, Inquiry, InquiryEvent

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False


def eml(body="Bitte um Angebot für 20 Stk Absperrklappen DN50 PN16 GGG40.",
        sender="einkauf@test-kunde.example", subject="Anfrage Klappen",
        message_id=None, in_reply_to=None, attachment=None, html=None):
    msg = EmailMessage()
    msg["From"] = f"Einkauf <{sender}>"
    msg["To"] = "anfragen@supplier.example"
    msg["Subject"] = subject
    msg["Message-ID"] = message_id or f"<{uuid.uuid4()}@test-kunde.example>"
    if in_reply_to:
        msg["In-Reply-To"] = in_reply_to
    if html is not None:
        msg.add_alternative(html, subtype="html")
    else:
        msg.set_content(body)
    if attachment is not None:
        name, payload = attachment
        msg.add_attachment(payload, maintype="application",
                           subtype="octet-stream", filename=name)
    return msg.as_bytes(), msg["Message-ID"]


# ------------------------------------------------------------- pure units

def test_normalize_subject_strips_reply_prefixes():
    assert normalize_subject("AW: WG: Anfrage  Klappen") == "anfrage klappen"
    assert normalize_subject("Fwd: Re: Angebot") == "angebot"
    assert normalize_subject(None) == ""


def test_content_fingerprint_ignores_whitespace_not_content():
    a = content_fingerprint("20 Stk  DN50\n GGG40", [])
    assert a == content_fingerprint("20 stk dn50 ggg40", [])
    assert a != content_fingerprint("20 stk dn65 ggg40", [])
    assert a != content_fingerprint("20 stk dn50 ggg40", ["deadbeef"])


def test_forward_origin_finds_quoted_sender():
    body = ("FYI, bitte anbieten.\n\n"
            "Von: Hans Pichler <h.pichler@bauhaus.example>\n"
            "Gesendet: Montag, 13. Juli 2026\n"
            "Betreff: Anfrage\n\n20 Klappen bitte")
    assert forward_origin(body, "einkauf@test-kunde.example") == \
        "h.pichler@bauhaus.example"
    assert forward_origin("kein Forward hier", "a@b.example") is None


# ------------------------------------------------------------- DB-backed

@pytest.fixture()
def session(tmp_path, monkeypatch):
    if not DB:
        pytest.skip("no database reachable")
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


def _inquiry_count(session, sender):
    return session.execute(
        select(func.count()).select_from(Inquiry)
        .where(Inquiry.sender_email == sender)).scalar_one()


def test_ingest_creates_received_inquiry_with_archive(session, tmp_path):
    sender = f"e-{uuid.uuid4().hex[:8]}@neu-kunde.example"
    raw, mid = eml(sender=sender, attachment=("liste.xlsx", b"PK\x03\x04data"))
    result = ingest_eml(session, raw)
    session.commit()

    assert result.status == "created"
    inq = session.get(Inquiry, result.inquiry_id)
    assert inq.status == "received" and inq.sender_email == sender
    msg = session.execute(select(InboundMessage).where(
        InboundMessage.inquiry_id == inq.id)).scalars().one()
    assert msg.message_id_header == mid
    assert msg.raw_uri and (tmp_path / "eml").exists()
    (att,) = msg.attachments
    assert att["name"] == "liste.xlsx" and att["sha256"] and att["uri"]
    genesis = session.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == inq.id)).scalars().one()
    assert genesis.actor == "worker:intake" and genesis.from_state is None


def test_same_message_id_is_idempotent(session):
    sender = f"e-{uuid.uuid4().hex[:8]}@doppel.example"
    raw, mid = eml(sender=sender)
    first = ingest_eml(session, raw)
    session.commit()
    second = ingest_eml(session, raw)
    session.commit()
    assert second.status == "duplicate"
    assert second.inquiry_id == first.inquiry_id
    assert _inquiry_count(session, sender) == 1


def test_reply_attaches_instead_of_new_inquiry(session):
    sender = f"e-{uuid.uuid4().hex[:8]}@reply.example"
    raw, mid = eml(sender=sender)
    first = ingest_eml(session, raw)
    session.commit()
    reply_raw, _ = eml(sender=sender, subject="AW: Anfrage Klappen",
                       body="Werkstoff bitte 1.4408. LG",
                       in_reply_to=mid)
    second = ingest_eml(session, reply_raw)
    session.commit()
    assert second.status == "attached"
    assert second.inquiry_id == first.inquiry_id
    assert _inquiry_count(session, sender) == 1
    n_msgs = session.execute(
        select(func.count()).select_from(InboundMessage)
        .where(InboundMessage.inquiry_id == first.inquiry_id)).scalar_one()
    assert n_msgs == 2


def test_missing_message_id_never_collides(session):
    """Uploads/exotic senders have no Message-ID; several must coexist."""
    sender = f"e-{uuid.uuid4().hex[:8]}@ohne-id.example"
    for body in ("Anfrage eins bitte anbieten heute",
                 "Anfrage zwei völlig anders morgen"):
        msg = EmailMessage()
        msg["From"] = sender
        msg["Subject"] = "Anfrage"
        msg.set_content(body)
        raw = msg.as_bytes()  # deliberately no Message-ID header
        assert ingest_eml(session, raw).status == "created"
        session.commit()
    assert _inquiry_count(session, sender) == 2


def test_sender_domain_matches_customer(session):
    domain = f"kunde-{uuid.uuid4().hex[:8]}.example"
    customer = Customer(name="Matcher GmbH", default_email_domain=domain)
    session.add(customer)
    session.commit()
    raw, _ = eml(sender=f"einkauf@{domain}")
    result = ingest_eml(session, raw)
    session.commit()
    assert session.get(Inquiry, result.inquiry_id).customer_id == customer.id
    # unknown domain -> created anyway, customer NULL
    raw2, _ = eml(sender=f"neu@{uuid.uuid4().hex[:8]}-fremd.example")
    result2 = ingest_eml(session, raw2)
    session.commit()
    assert session.get(Inquiry, result2.inquiry_id).customer_id is None


def test_manual_forward_is_flagged_not_suppressed(session):
    """Same content, different Message-ID (manual re-forward): second
    inquiry IS created but carries the suspicion evidence at birth."""
    # unique DOMAIN per run: suspicion matching is domain-wide, and the
    # dev DB keeps rows from previous runs (documented pitfall)
    sender = f"einkauf@{uuid.uuid4().hex[:8]}-forward.example"
    body = "Bitte anbieten: 8 Stk Absperrklappe DN80 PN16 1.4408, KW 33."
    raw1, _ = eml(sender=sender, body=body, subject="Anfrage BV Süd")
    first = ingest_eml(session, raw1)
    session.commit()
    raw2, _ = eml(sender=sender, body=body, subject="WG: Anfrage BV Süd")
    second = ingest_eml(session, raw2)
    session.commit()

    assert second.status == "created"          # never suppressed
    assert _inquiry_count(session, sender) == 2
    assert len(second.suspects) == 1
    suspect = second.suspects[0]
    assert suspect["inquiry_id"] == str(first.inquiry_id)
    assert "content_fingerprint" in suspect["signals"]
    assert "subject_match" in suspect["signals"]
    genesis = session.execute(
        select(InquiryEvent)
        .where(InquiryEvent.inquiry_id == second.inquiry_id)
    ).scalars().one()
    assert genesis.detail["duplicate_suspects"] == second.suspects


def test_short_body_alone_does_not_fingerprint(session):
    """'Bitte Angebot' twice must NOT flag on content (too generic) —
    only via subject if that matches."""
    sender = f"einkauf@{uuid.uuid4().hex[:8]}-kurz.example"
    raw1, _ = eml(sender=sender, body="Bitte Angebot", subject="Anfrage A")
    ingest_eml(session, raw1)
    session.commit()
    raw2, _ = eml(sender=sender, body="Bitte Angebot", subject="Anfrage B")
    second = ingest_eml(session, raw2)
    session.commit()
    assert all("content_fingerprint" not in s["signals"]
               for s in second.suspects)


def test_html_only_body_is_stripped(session):
    sender = f"e-{uuid.uuid4().hex[:8]}@html.example"
    raw, _ = eml(sender=sender, html=(
        "<html><body><p>Bitte Angebot: <b>5 St&#252;ck</b> "
        "Kugelhahn DN25</p></body></html>"))
    result = ingest_eml(session, raw)
    session.commit()
    msg = session.execute(select(InboundMessage).where(
        InboundMessage.inquiry_id == result.inquiry_id)).scalars().one()
    assert "5 Stück" in msg.body_text and "<b>" not in msg.body_text


def test_oversized_attachment_noted_not_stored(session, monkeypatch):
    import app.intake as intake_mod
    monkeypatch.setattr(intake_mod, "ATTACHMENT_SIZE_CAP", 10)
    sender = f"e-{uuid.uuid4().hex[:8]}@gross.example"
    raw, _ = eml(sender=sender, attachment=("cad.zip", b"x" * 100))
    result = ingest_eml(session, raw)
    session.commit()
    msg = session.execute(select(InboundMessage).where(
        InboundMessage.inquiry_id == result.inquiry_id)).scalars().one()
    (att,) = msg.attachments
    assert att["skipped"] == "size_cap" and "uri" not in att


def test_unknown_charset_never_blocks_the_front_door():
    """Real German mailers declare charset="" / unknown-8bit / cp-850.
    get_content() raises LookupError on all of them, and that escaped
    parse_eml and aborted the whole intake batch."""
    for charset in ('""', "unknown-8bit", "cp-850", "x-broken"):
        raw = (f'From: kunde@firma.example\r\nSubject: Anfrage\r\n'
               f'Message-ID: <c-{charset}@firma.example>\r\n'
               f'Content-Type: text/plain; charset={charset}\r\n\r\n'
               f'Bitte Angebot DN50\r\n').encode()
        assert "Bitte Angebot DN50" in parse_eml(raw).body_text


def test_forged_wildcard_domain_never_binds_a_real_customer(session):
    """domain went into ILIKE, where % and _ are wildcards: a forged
    'From: attacker@%' matched the first customer row and inherited that
    customer's identity and Stammrabatt."""
    from app.intake import _match_customer
    assert _match_customer(session, "attacker@%") is None
    assert _match_customer(session, "x@_ompany.example") is None


def test_reply_the_pipeline_cannot_act_on_is_flagged(session):
    """A reply threaded onto a won/lost/in_review inquiry landed as an
    inbound row with no event and no flag — invisible to the reviewer."""
    from app.models import InquiryEvent
    from app.state_machine import S, create_inquiry, transition

    inquiry = create_inquiry(session, actor="worker:t",
                             sender_email="kunde@firma.example")
    for to, actor in ((S.PARSING, "worker:t"), (S.EXTRACTING, "worker:t"),
                      (S.GAP_CHECK, "worker:t"), (S.MATCHING, "worker:t"),
                      (S.PRICING, "worker:t"), (S.IN_REVIEW, "worker:t")):
        transition(session, inquiry, to, actor=actor)
    first = InboundMessage(
        inquiry_id=inquiry.id, channel="email",
        sender_email="kunde@firma.example", subject="Anfrage",
        message_id_header="<orig@firma.example>")
    session.add(first)
    session.flush()

    reply = (b'From: kunde@firma.example\r\nSubject: Re: Anfrage\r\n'
             b'Message-ID: <reply-1@firma.example>\r\n'
             b'In-Reply-To: <orig@firma.example>\r\n'
             b'Content-Type: text/plain; charset=utf-8\r\n\r\n'
             b'Koennen Sie noch DN80 dazunehmen?\r\n')
    result = ingest_eml(session, reply)
    session.flush()

    assert result.status == "attached" and result.resumed is False
    events = session.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == inquiry.id)).scalars().all()
    flagged = [e for e in events if (e.detail or {}).get("unhandled_reply")]
    assert len(flagged) == 1
    assert session.get(Inquiry, inquiry.id).status == "in_review"
    session.rollback()


def test_poll_chain_never_arms_a_second_poller(monkeypatch):
    """poll_intake re-arms and THEN raises on batch failures; RQ retries
    re-run the whole function. Without the duplicate guard every retry
    armed another poller — 4 after one interval, 16 after two (4^n),
    each with its own IMAP login."""
    import app.workers.intake as wi

    armed = []
    monkeypatch.setattr("app.workers.queue.enqueue_at",
                        lambda *a, **k: armed.append(a))
    monkeypatch.setattr("app.workers.queue.chain_already_armed",
                        lambda suffix, queue="followup": bool(armed))

    wi._reschedule()   # first run arms the chain
    wi._reschedule()   # the RQ retry must find it armed and do nothing
    wi._reschedule()
    assert len(armed) == 1


def test_reschedule_survives_unreachable_redis(monkeypatch):
    """The guard is best-effort: a Redis outage in the CHECK must not
    prevent the re-arm attempt (which fails visibly on its own)."""
    import app.workers.intake as wi

    armed = []

    def boom(*a, **k):
        raise ConnectionError("redis down")

    monkeypatch.setattr("app.workers.queue.chain_already_armed", boom)
    monkeypatch.setattr("app.workers.queue.enqueue_at",
                        lambda *a, **k: armed.append(a))
    wi._reschedule()
    assert len(armed) == 1


def test_oversized_headers_are_bounded_not_poisonous(session):
    """A folded Subject unfolds to arbitrary length; one oversize header
    aborted the INSERT after parsing succeeded — the mail then failed
    identically on every poll, a permanent front-door failure."""
    from email.message import EmailMessage

    message_id = f"<oversize-{uuid.uuid4().hex}@example.com>"
    msg = EmailMessage()
    msg["From"] = "kunde@example.com"
    msg["To"] = "intake@example.com"
    msg["Subject"] = "Anfrage " + "sehr lange Betreffzeile " * 60  # > 998
    msg["Message-ID"] = message_id
    msg.set_content("2 Stk Kugelhahn DN25")

    result = ingest_eml(session, msg.as_bytes())
    session.commit()
    assert result.status == "created"
    stored = session.execute(
        select(InboundMessage).where(
            InboundMessage.message_id_header == message_id)).scalars().one()
    assert len(stored.subject) <= 998


def test_html_stripping_is_linear_on_unclosed_blocks():
    """The old regex backtracked quadratically on unclosed <script>/
    <style>: a crafted mail to the public intake address pinned the
    worker for its whole job timeout, three retries long."""
    import time

    from app.intake import _html_to_text

    evil = "<style>" + "<b " * 40000            # unclosed, tag-dense
    started = time.monotonic()
    _html_to_text(evil)
    assert time.monotonic() - started < 2.0

    evil = "<script>x" * 3000                    # many unclosed opens
    started = time.monotonic()
    _html_to_text(evil)
    assert time.monotonic() - started < 2.0

    # semantics unchanged for well-formed mail
    html = ("<html><style>p{color:red}</style><body><p>2 Stk "
            "<b>Kugelhahn</b> DN25</p><script>track()</script>"
            "</body></html>")
    text = " ".join(_html_to_text(html).split())
    assert "Kugelhahn" in text and "DN25" in text
    assert "color" not in text and "track" not in text


def test_smtp_connect_failure_releases_the_sending_claim(monkeypatch):
    """A DNS blip BEFORE any delivery attempt poisoned an approved touch
    as 'sending' forever — human intervention for a mail that provably
    never left. Pre-handover failures now release the claim."""
    from datetime import datetime, timedelta, timezone
    from decimal import Decimal

    import app.mailer as mailer_mod
    from app.mailer import MailerConnectFailed
    from app.models import FollowUp, Quote
    from app.state_machine import create_inquiry
    from app.workers.followup import send_followup_job

    monkeypatch.setattr(settings, "smtp_host", "smtp.test.invalid")

    class RefusingSMTP:
        def __init__(self, *a, **k):
            raise ConnectionRefusedError("refused")

    monkeypatch.setattr(mailer_mod.smtplib, "SMTP", RefusingSMTP)

    session = SessionLocal()
    try:
        inq = create_inquiry(session, actor="worker:t",
                             sender_email="conn-fail@probe.example")
        quote = Quote(inquiry_id=inq.id, version=1,
                      total_net=Decimal("1.00"))
        session.add(quote)
        session.flush()
        touch = FollowUp(quote_id=quote.id, touch_no=1,
                         due_at=datetime.now(timezone.utc)
                         + timedelta(days=3),
                         status="approved", draft_email="Hallo")
        session.add(touch)
        session.commit()
        touch_id = str(touch.id)
    finally:
        session.close()

    with pytest.raises(MailerConnectFailed):
        send_followup_job(touch_id)

    session = SessionLocal()
    try:
        refreshed = session.get(FollowUp, uuid.UUID(touch_id))
        assert refreshed.status == "approved"   # claim released, retryable
    finally:
        session.close()
