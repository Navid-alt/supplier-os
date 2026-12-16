"""Capture path (M1/I2) through the real API: a reviewer's upload becomes
an RFC822 message on the SAME ingestion core (archive, dedupe, pipeline
hand-off); idempotent per capture_id; an inquiry without a mailable
sender degrades to 'Rückfrage telefonisch klären' instead of a stuck
draft, the mail gates refuse it, and 'Absender nachtragen' recovers it.
DB-backed; auto-skips without a database."""

import email
import email.policy
import uuid

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select, text

import app.mailer as mailer_mod
import app.workers.gap_check as gap_worker
from app.auth import SESSION_COOKIE, make_session_token
from app.config import settings
from app.drafting import DraftResult
from app.intake import CAPTURE_PLACEHOLDER, FLAG_NO_SENDER
from app.main import app
from app.models import (
    Clarification,
    Correction,
    Customer,
    CustomerContact,
    InboundMessage,
    Inquiry,
    InquiryEvent,
    Position,
    Quote,
)
from app.state_machine import S, transition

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
def enqueued(monkeypatch):
    calls = []
    import app.workers.queue as q
    monkeypatch.setattr(q, "enqueue",
                        lambda stage, fn, *a, **k: calls.append((stage, a)))
    monkeypatch.setattr(q, "enqueue_at", lambda *a, **k: None)
    return calls


@pytest.fixture()
def client(tmp_path, monkeypatch, enqueued):
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", REVIEWER)
    monkeypatch.setattr(settings, "smtp_host", "smtp.test.invalid")
    monkeypatch.setattr(mailer_mod.smtplib, "SMTP", FakeSMTP)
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


def capture(client, note="", files=(), **fields):
    data = {"note": note, **{k: v for k, v in fields.items()
                             if v is not None}}
    multipart = [("files", (name, payload, mime))
                 for name, payload, mime in files]
    return client.post("/inquiries/capture", data=data,
                       files=multipart or None)


def genesis(session, inquiry_id):
    return session.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == inquiry_id,
        InquiryEvent.from_state.is_(None))).scalars().one().detail


# ---------------------------------------------------------------- capture

def test_capture_runs_the_ordinary_ingestion_core(client, session, enqueued,
                                                  tmp_path):
    csv_payload = "Menge;Artikel\n20;Kugelhähne DN25\n".encode("cp1252")
    response = capture(
        client, note="Herr Meier hat angerufen: 20 Kugelhähne DN25, "
                     "Liste im Anhang.",
        files=[("liste.csv", csv_payload, "text/csv"),
               ("whatsapp.jpg", b"\xff\xd8\xff\xe0jpeg", "image/jpeg")],
        sender_email="Meier <Meier.Haustechnik@Example.com>",
        subject="Telefonat Meier")
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "created" and body["enqueued"] == "parsing"
    iid = uuid.UUID(body["inquiry_id"])
    assert enqueued[-1] == ("parsing", (str(iid),))

    inquiry = session.get(Inquiry, iid)
    assert inquiry.status == "received"
    assert inquiry.sender_email == "meier.haustechnik@example.com"
    message = session.execute(select(InboundMessage).where(
        InboundMessage.inquiry_id == iid)).scalars().one()
    assert message.channel == "capture"
    assert message.subject == "Telefonat Meier"
    assert "20 Kugelhähne DN25" in message.body_text
    assert message.message_id_header.endswith("@capture.invalid>")
    names = [a["name"] for a in message.attachments]
    assert names == ["liste.csv", "whatsapp.jpg"]
    # the raw .eml is archived like any mail, attachment bytes untouched
    from app import rawstore
    raw = rawstore.resolve(message.raw_uri).read_bytes()
    archived = email.message_from_bytes(raw, policy=email.policy.default)
    assert archived["X-Captured-By"] == REVIEWER
    stored_csv = rawstore.resolve(message.attachments[0]["uri"]).read_bytes()
    assert stored_csv == csv_payload

    detail = genesis(session, iid)
    assert detail["channel"] == "capture"
    assert detail["captured_by"] == REVIEWER
    assert "flags" not in detail          # mailable sender, German note


def test_same_capture_id_never_makes_a_second_inquiry(client, session,
                                                      enqueued):
    capture_id = uuid.uuid4().hex
    first = capture(client, note="5 Stk Klappe DN80", capture_id=capture_id,
                    sender_email="a@idem.example").json()
    enqueued.clear()
    again = capture(client, note="5 Stk Klappe DN80", capture_id=capture_id,
                    sender_email="a@idem.example").json()
    assert again["status"] == "duplicate"
    assert again["inquiry_id"] == first["inquiry_id"]
    # still 'received' -> the resend re-arms parsing (queue-outage path)
    assert again["enqueued"] == "parsing" and len(enqueued) == 1
    count = session.execute(select(func.count()).select_from(Inquiry).where(
        Inquiry.sender_email == "a@idem.example")).scalar_one()
    assert count == 1


def test_concurrent_double_submit_is_a_duplicate_not_a_500(client,
                                                           monkeypatch):
    """Two in-flight submits of the same form: both pass the Message-ID
    check, the unique constraint lets one INSERT win. The loser used to
    surface as a 500; it now retries into the dedupe path."""
    import app.intake as intake_mod
    from app.intake import ingest_eml

    real_store = intake_mod._store_raw
    competitor = {}

    def racing_store(raw, mail):
        if not competitor:
            competitor["raw"] = raw
            other = SessionLocal()
            try:        # the other request commits between check and INSERT
                competitor["result"] = ingest_eml(
                    other, raw, channel="capture", captured_by=REVIEWER)
                other.commit()
            finally:
                other.close()
        return real_store(raw, mail)

    monkeypatch.setattr(intake_mod, "_store_raw", racing_store)
    response = capture(client, note="Doppelklick 3 Klappen",
                       capture_id=uuid.uuid4().hex,
                       sender_email="race@doppel.example",
                       files=[("whatsapp.jpg", b"\xff\xd8screenshot",
                               "image/jpeg")])
    assert response.status_code == 200, response.text
    body = response.json()
    assert body["status"] == "duplicate"
    assert body["inquiry_id"] == str(competitor["result"].inquiry_id)

    # review find: the LOSER's archived copy (its .eml and the
    # screenshot) stayed on disk with no row pointing at it — outside
    # every retention scrub and Art.-17 purge. Only the winner's remain.
    from app import rawstore
    root = rawstore.root()
    on_disk = {p for p in root.rglob("*") if p.is_file()
               and p.parent.name in ("eml", "att")}
    with SessionLocal() as s:
        (winner,) = s.execute(select(InboundMessage).where(
            InboundMessage.inquiry_id
            == competitor["result"].inquiry_id)).scalars().all()
        referenced = {rawstore.resolve(winner.raw_uri)} | {
            rawstore.resolve(a["uri"]) for a in winner.attachments}
    assert len(referenced) == 2 and on_disk == referenced


def test_raw_files_live_and_die_with_their_transaction(tmp_path,
                                                       monkeypatch):
    """rawstore.discard_unless_committed: a file written for a
    transaction (or savepoint) that never commits is deleted with it;
    a released savepoint hands its files to the parent."""
    from app import rawstore
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))

    def write(name):
        path = tmp_path / name
        path.write_text("Kundentext", encoding="utf-8")
        return rawstore.relativize(path)

    with SessionLocal() as s:
        rawstore.discard_unless_committed(s, write("committed.txt"))
        s.commit()
        rawstore.discard_unless_committed(s, write("rolled_back.txt"))
        s.rollback()
        rawstore.discard_unless_committed(s, write("closed.txt"))
    with SessionLocal() as s:
        with s.begin_nested() as savepoint:
            rawstore.discard_unless_committed(s, write("savepoint.txt"))
            savepoint.rollback()
        with s.begin_nested():
            rawstore.discard_unless_committed(s, write("released.txt"))
        s.commit()
    with SessionLocal() as s:
        with s.begin_nested():
            rawstore.discard_unless_committed(s, write("released_lost.txt"))
        s.rollback()
    assert sorted(p.name for p in tmp_path.iterdir()) == [
        "committed.txt", "released.txt"]


def test_capture_without_sender_is_flagged_not_addressed(client, session):
    response = capture(client, note="Anruf: 3 Kugelhähne DN20 PN40")
    iid = uuid.UUID(response.json()["inquiry_id"])
    inquiry = session.get(Inquiry, iid)
    assert inquiry.sender_email is None and inquiry.customer_id is None
    message = session.execute(select(InboundMessage).where(
        InboundMessage.inquiry_id == iid)).scalars().one()
    assert message.sender_email is None      # placeholder never stored
    # customer-facing default: the quote mail threads as "AW: <subject>"
    assert message.subject.startswith("Ihre Anfrage vom ")
    assert FLAG_NO_SENDER in genesis(session, iid)["flags"]
    assert CAPTURE_PLACEHOLDER.endswith(".invalid")


def test_pasted_mail_names_its_sender_by_header_only(client, session):
    """A reviewer pasting a customer's mail into the capture form: the
    explicit 'Von:' header line is the sender; an address in prose is
    not (that would be a guess)."""
    pasted = capture(client, note=(
        "Von: Hans Pichler <H.Pichler@paste-kunde.example>\n"
        "Gesendet: Montag\nBetreff: Anfrage\n\n20 Klappen DN50"))
    iid = uuid.UUID(pasted.json()["inquiry_id"])
    assert session.get(Inquiry, iid).sender_email == \
        "h.pichler@paste-kunde.example"
    assert genesis(session, iid)["forward_origin_source"] == "text"

    prose = capture(client, note="Herr Meier (meier@prosa.example) rief an")
    iid = uuid.UUID(prose.json()["inquiry_id"])
    assert session.get(Inquiry, iid).sender_email is None
    assert FLAG_NO_SENDER in genesis(session, iid)["flags"]


def test_capture_binds_a_known_contact(client, session):
    customer = Customer(name="Capture-Kunde",
                        erp_customer_no=f"C-{uuid.uuid4().hex[:8]}")
    session.add(customer)
    session.flush()
    address = f"office-{uuid.uuid4().hex[:6]}@gmx.at"
    session.add(CustomerContact(customer_id=customer.id, email=address))
    session.commit()
    iid = capture(client, note="2 Klappen DN100",
                  sender_email=address).json()["inquiry_id"]
    assert session.get(Inquiry, uuid.UUID(iid)).customer_id == customer.id


@pytest.mark.parametrize("fields,files,status", [
    ({}, [], 422),                                         # nothing at all
    ({"sender_email": "kein-mail"}, [], 422),
    ({"capture_id": "../../etc"}, [], 422),
    ({"inquiry_id": "keine-uuid"}, [], 422),
    ({"inquiry_id": str(uuid.uuid4())}, [], 404),
])
def test_capture_validation(client, fields, files, status):
    note = "" if not fields else "Notiz"
    assert capture(client, note=note, files=files, **fields).status_code \
        == status


def test_capture_caps(client, monkeypatch):
    import app.capture as capture_mod
    import app.intake as intake_mod
    monkeypatch.setattr(intake_mod, "ATTACHMENT_SIZE_CAP", 10)
    monkeypatch.setattr(capture_mod, "ATTACHMENT_SIZE_CAP", 10)
    big = capture(client, note="x", files=[("gross.pdf", b"x" * 50,
                                            "application/pdf")])
    assert big.status_code == 413 and "gross.pdf" in big.json()["detail"]

    monkeypatch.setattr(capture_mod, "MAX_CAPTURE_FILES", 1)
    many = capture(client, note="x", files=[
        (f"f{i}.txt", b"x", "text/plain") for i in range(3)])
    assert many.status_code in (400, 413)

    monkeypatch.setattr(capture_mod, "MAX_CAPTURE_BYTES", 5)
    huge = capture(client, note="x" * 100)
    assert huge.status_code == 413


def test_capture_requires_login(client):
    client.cookies.clear()
    assert capture(client, note="x").status_code == 401


def test_capture_header_injection_is_neutralized(client, session):
    iid = capture(client, note="x",
                  subject="Anfrage\r\nBcc: opfer@example.com",
                  sender_email="a@inj.example").json()["inquiry_id"]
    message = session.execute(select(InboundMessage).where(
        InboundMessage.inquiry_id == uuid.UUID(iid))).scalars().one()
    assert "\n" not in message.subject and "Bcc" in message.subject
    from app import rawstore
    raw = rawstore.resolve(message.raw_uri).read_bytes()
    assert b"\nBcc:" not in raw


# ------------------------------------------- no mailable sender: degrade

def _stub_draft(monkeypatch):
    calls = []

    def fake(session, inquiry, report, matrix, **kw):
        calls.append(inquiry.id)
        return DraftResult(subject="AW", body="Welche Druckstufe?")
    monkeypatch.setattr(gap_worker, "draft_clarification", fake)
    return calls


def _to_gap_check(session, iid, specs):
    inquiry = session.get(Inquiry, iid)
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK):
        transition(session, inquiry, to, actor="worker:t")
    session.add(Position(inquiry_id=iid, line_no=1, quantity=2, unit="Stk",
                         product_family="kugelhahn", specs=specs,
                         confidence={}))
    session.commit()


def test_gaps_without_mailable_sender_park_for_a_phone_call(
        client, session, monkeypatch):
    drafts = _stub_draft(monkeypatch)
    iid = uuid.UUID(capture(client, note="Anruf: 2 Kugelhähne DN15")
                    .json()["inquiry_id"])
    _to_gap_check(session, iid, {"dn": 15, "werkstoff": "1.4408",
                                 "anschluss": "AG"})       # pn missing
    gap_worker.run_gap_check(str(iid))
    session.expire_all()

    inquiry = session.get(Inquiry, iid)
    assert inquiry.status == "awaiting_clarification"
    assert drafts == []                        # no LLM spend, no draft
    assert session.execute(select(Clarification).where(
        Clarification.inquiry_id == iid)).scalars().all() == []
    event = session.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == iid,
        InquiryEvent.to_state == "awaiting_clarification")).scalars().one()
    assert event.detail["phone_clarification"] is True
    assert event.detail["note"] == "Rückfrage telefonisch klären"
    assert {"line_no": 1, "field": "pn"} in event.detail["open_gaps"]

    view = client.get(f"/inquiries/{iid}/intake").json()
    assert view["mailable"] is False
    assert view["phone_clarification"]["open_gaps"]
    row = next(r for r in client.get("/inquiries?limit=200").json()
               if r["id"] == str(iid))
    assert row["intake"]["phone_clarification"] is True
    assert row["intake"]["channel"] == "capture"


def test_phone_park_names_its_gaps_like_the_gap_panel(
        client, session, monkeypatch):
    """The merged gap engine reports a missing quantity by its key; the
    intake panel's own label table knew no 'quantity' and rendered
    'Position 1: quantity fehlt' next to the gap panel's 'Menge'. The
    server labels the phone park's gaps with the gap panel's labels."""
    _stub_draft(monkeypatch)
    iid = uuid.UUID(capture(client, note="Anruf: Kugelhähne DN15")
                    .json()["inquiry_id"])
    inquiry = session.get(Inquiry, iid)
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK):
        transition(session, inquiry, to, actor="worker:t")
    session.add(Position(inquiry_id=iid, line_no=1, quantity=None,
                         unit=None, product_family="kugelhahn",
                         specs={"dn": 15, "werkstoff": "1.4408",
                                "anschluss": "AG"}, confidence={}))
    session.commit()
    gap_worker.run_gap_check(str(iid))
    session.expire_all()

    view = client.get(f"/inquiries/{iid}/intake").json()
    gaps = {g["field"]: g for g in view["phone_clarification"]["open_gaps"]}
    assert gaps["quantity"]["label"] == "Menge"
    assert gaps["pn"]["label"] == "Druckstufe (PN)"
    parked = client.get(f"/inquiries/{iid}/review").json()["parked"]
    assert {(g["field"], g["label"]) for g in parked["open_gaps"]} == {
        (g["field"], g["label"]) for g in gaps.values()}


def test_mailable_capture_still_drafts_normally(client, session,
                                                monkeypatch):
    drafts = _stub_draft(monkeypatch)
    iid = uuid.UUID(capture(client, note="2 Kugelhähne DN15",
                            sender_email="kunde@mailbar.example")
                    .json()["inquiry_id"])
    _to_gap_check(session, iid, {"dn": 15, "werkstoff": "1.4408",
                                 "anschluss": "AG"})
    gap_worker.run_gap_check(str(iid))
    assert drafts == [iid]


def test_phone_answer_capture_resumes_the_inquiry(client, session,
                                                  monkeypatch, enqueued):
    _stub_draft(monkeypatch)
    iid = uuid.UUID(capture(client, note="Anruf: 2 Kugelhähne DN15")
                    .json()["inquiry_id"])
    _to_gap_check(session, iid, {"dn": 15, "werkstoff": "1.4408",
                                 "anschluss": "AG"})
    gap_worker.run_gap_check(str(iid))

    enqueued.clear()
    answer = capture(client, note="Rückruf: PN40", inquiry_id=str(iid))
    assert answer.status_code == 200, answer.text
    assert answer.json()["status"] == "attached"
    assert answer.json()["enqueued"] == "extraction"
    session.expire_all()
    assert session.get(Inquiry, iid).status == "extracting"
    event = session.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == iid,
        InquiryEvent.to_state == "extracting",
        InquiryEvent.actor == "worker:intake")).scalars().one()
    assert event.detail["captured_by"] == REVIEWER
    messages = session.execute(select(InboundMessage).where(
        InboundMessage.inquiry_id == iid)).scalars().all()
    assert len(messages) == 2 and {m.channel for m in messages} == {
        "capture"}


def test_mail_gates_refuse_an_unmailable_sender(client, session):
    iid = uuid.UUID(capture(client, note="Anruf").json()["inquiry_id"])
    clarification = Clarification(inquiry_id=iid, round_no=1,
                                  missing_fields=[], status="draft",
                                  draft_email="Frage")
    session.add(clarification)
    session.commit()
    refused = client.post(f"/clarifications/{clarification.id}/approve")
    assert refused.status_code == 409
    assert "telefonisch" in refused.json()["detail"]
    session.expire_all()
    assert session.get(Clarification, clarification.id).status == "draft"

    inquiry = session.get(Inquiry, iid)
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING, S.PRICING,
               S.IN_REVIEW):
        transition(session, inquiry, to, actor="worker:t")
    session.add(Quote(inquiry_id=iid, version=1, status="draft"))
    session.commit()
    approve = client.post(f"/inquiries/{iid}/approve")
    assert approve.status_code == 409
    assert "Absender nachtragen" in approve.json()["detail"]
    session.expire_all()
    assert session.get(Inquiry, iid).status == "in_review"   # gate untouched
    assert FakeSMTP.sent == []


def test_set_sender_recovers_a_phone_parked_inquiry(client, session,
                                                    monkeypatch, enqueued):
    _stub_draft(monkeypatch)
    customer = Customer(name="Nachtrag GmbH",
                        erp_customer_no=f"N-{uuid.uuid4().hex[:8]}",
                        default_email_domain=f"nachtrag-{uuid.uuid4().hex[:6]}"
                                             ".example")
    session.add(customer)
    session.commit()
    iid = uuid.UUID(capture(client, note="Anruf: 2 Kugelhähne DN15")
                    .json()["inquiry_id"])
    _to_gap_check(session, iid, {"dn": 15, "werkstoff": "1.4408",
                                 "anschluss": "AG"})
    gap_worker.run_gap_check(str(iid))

    enqueued.clear()
    address = f"Einkauf@{customer.default_email_domain}"
    response = client.patch(f"/inquiries/{iid}/sender",
                            json={"sender_email": address})
    assert response.status_code == 200, response.text
    out = response.json()
    assert out["resumed"] is True and out["customer"] == "Nachtrag GmbH"
    assert enqueued == [("extraction", (str(iid),))]
    session.expire_all()
    inquiry = session.get(Inquiry, iid)
    assert inquiry.sender_email == address.lower()
    assert inquiry.customer_id == customer.id
    assert inquiry.status == "extracting"
    fields = {c.field for c in session.execute(select(Correction).where(
        Correction.inquiry_id == iid)).scalars()}
    assert fields == {"sender_email", "customer_id"}

    # a real address is never overwritten through this door
    again = client.patch(f"/inquiries/{iid}/sender",
                         json={"sender_email": "anders@x.example"})
    assert again.status_code == 409


def test_set_sender_refuses_unusable_addresses(client, session,
                                               monkeypatch):
    monkeypatch.setattr(settings, "internal_domains", "eigene.example")
    iid = capture(client, note="Anruf").json()["inquiry_id"]
    for bad in ("", "kein-mail", "x@eigene.example", "y@capture.invalid"):
        response = client.patch(f"/inquiries/{iid}/sender",
                                json={"sender_email": bad})
        assert response.status_code == 422, bad


def test_inbox_and_intake_view_carry_the_badges(client, session,
                                                monkeypatch):
    monkeypatch.setattr(settings, "internal_domains", "wir.example")
    from email.message import EmailMessage

    from app.intake import ingest_eml
    msg = EmailMessage()
    msg["From"] = "max@wir.example"
    msg["Subject"] = "WG: RFQ"
    msg["Message-ID"] = f"<{uuid.uuid4()}@wir.example>"
    msg.set_content(
        "bitte anbieten\n\nFrom: John <john@buyer-uk.example>\n\n"
        "Dear Sir or Madam, please send us a quotation for the following "
        "items: 20 pcs butterfly valve DN50. Best regards")
    iid = ingest_eml(session, msg.as_bytes()).inquiry_id
    session.commit()

    row = next(r for r in client.get("/inquiries?limit=200").json()
               if r["id"] == str(iid))
    intake = row["intake"]
    assert intake["channel"] == "email"
    assert intake["forwarded_by"] == "max@wir.example"
    assert intake["language"] == "en" and intake["language_sure"] is True
    assert intake["mailable"] is True and intake["reference"] is None

    view = client.get(f"/inquiries/{iid}/intake").json()
    assert view["sender_email"] == "john@buyer-uk.example"
    assert "Anfrage auf Englisch — Kundenausgabe auf Englisch" in view["flags"]
    assert client.get(f"/inquiries/{uuid.uuid4()}/intake").status_code == 404
