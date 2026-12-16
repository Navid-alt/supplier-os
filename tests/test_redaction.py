"""S7d: the DSGVO redaction job — retention scrub past the window,
Art.-17 purge for one inquiry, idempotency, aggregate survival, and
the sole-sanctioned-writer doctrine (redacted_at set exactly here)."""

import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, text

from app.db import SessionLocal, engine
from app.models import Correction, InboundMessage, Inquiry, LlmCall, OutboundMessage
from app.redaction import purge_inquiry, retention_scrub

try:
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

pytestmark = pytest.mark.skipif(not DB, reason="no database reachable")

MARK = "s7red"
OLD = datetime.now(timezone.utc) - timedelta(days=800)   # > 24 months


@pytest.fixture()
def session(tmp_path, monkeypatch):
    from app.config import settings
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    s = SessionLocal()
    yield s
    s.rollback()
    inquiries = s.execute(select(Inquiry.id).where(
        Inquiry.sender_email.like(f"{MARK}%")
        | Inquiry.product_family.like(f"{MARK}%"))).scalars().all()
    if inquiries:
        from app.models import Clarification, ReviewerNote
        for model in (InboundMessage, OutboundMessage, Correction,
                      LlmCall, ReviewerNote, Clarification):
            column = model.inquiry_id
            s.query(model).filter(column.in_(inquiries)).delete(
                synchronize_session=False)
        from app.models import InquiryEvent
        s.query(InquiryEvent).filter(
            InquiryEvent.inquiry_id.in_(inquiries)).delete(
            synchronize_session=False)
        s.query(Inquiry).filter(Inquiry.id.in_(inquiries)).delete(
            synchronize_session=False)
    s.commit()
    s.close()


def _inquiry_with_content(session, tmp_path, created_at):
    from app.state_machine import create_inquiry
    inquiry = create_inquiry(
        session, actor="worker:test",
        sender_email=f"{MARK}-kunde@example.com",
        product_family=f"{MARK}-fam")
    raw = tmp_path / f"{uuid.uuid4().hex}.eml"
    raw.write_text("From: kunde@example.com\n\nDN100 bitte", "utf-8")
    message = InboundMessage(
        inquiry_id=inquiry.id, sender_email=f"{MARK}-kunde@example.com",
        subject="Anfrage Absperrklappen", body_text="Bitte DN100 PN16",
        raw_uri=str(raw), created_at=created_at)
    session.add(message)
    session.add(OutboundMessage(
        inquiry_id=inquiry.id, recipient=f"{MARK}-kunde@example.com",
        subject="Rückfrage", body_text="Welcher Werkstoff?",
        message_id_header=f"<{uuid.uuid4().hex}@test>",
        created_at=created_at))
    session.add(Correction(
        inquiry_id=inquiry.id, entity="position",
        record_id=uuid.uuid4(), field="dn", old_value="100",
        new_value="150", actor="reviewer@example.com",
        stage="in_review", created_at=created_at))
    session.add(LlmCall(
        inquiry_id=inquiry.id, task="extract",
        response_text='{"positions": []}', input_tokens=100,
        output_tokens=50, created_at=created_at))
    session.flush()
    return inquiry, message, raw


def test_retention_scrub_past_window_only(session, tmp_path):
    old_inquiry, old_message, old_raw = _inquiry_with_content(
        session, tmp_path, OLD)
    fresh_inquiry, fresh_message, fresh_raw = _inquiry_with_content(
        session, tmp_path, datetime.now(timezone.utc))
    stats = retention_scrub(session)
    assert stats["inbound"] >= 1
    session.refresh(old_message)
    assert old_message.body_text is None
    assert old_message.sender_email is None
    assert old_message.redacted_at is not None
    assert not old_raw.exists()                # file gone
    assert old_message.raw_uri                 # tombstone path stays
    session.refresh(fresh_message)
    assert fresh_message.body_text is not None   # window respected
    assert fresh_raw.exists()

    # aggregates survive: correction row structure + llm stats
    correction = session.execute(select(Correction).where(
        Correction.inquiry_id == old_inquiry.id)).scalars().one()
    assert correction.old_value is None
    assert correction.field == "dn"            # accuracy stats intact
    call = session.execute(select(LlmCall).where(
        LlmCall.inquiry_id == old_inquiry.id)).scalars().one()
    assert call.response_text is None
    assert call.input_tokens == 100            # cost stats intact

    # idempotent: second pass touches nothing new
    again = retention_scrub(session)
    assert again["inbound"] == 0 and again["corrections"] == 0


def test_art17_purge_is_immediate_and_keeps_the_trail(session,
                                                      tmp_path):
    inquiry, message, raw = _inquiry_with_content(
        session, tmp_path, datetime.now(timezone.utc))   # FRESH
    stats = purge_inquiry(session, inquiry.id)
    assert stats["inbound"] == 1
    session.refresh(message)
    assert message.body_text is None
    assert not raw.exists()
    session.refresh(inquiry)
    assert inquiry.sender_email is None
    # the audit trail survives — statuses are not personal data
    from app.models import InquiryEvent
    events = session.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == inquiry.id)).scalars().all()
    assert events                               # genesis event intact
    with pytest.raises(ValueError):
        purge_inquiry(session, uuid.uuid4())    # unknown = loud


def test_purge_removes_the_customers_own_words(session):
    """The mail rows were blanked while position.free_text (the
    customer's verbatim wording) and the clarification draft quoting it
    back survived — a "redacted" inquiry that still held their
    sentences is exactly the false compliance record this module
    forbids."""
    from datetime import datetime, timedelta, timezone
    from decimal import Decimal

    from app.models import Clarification, FollowUp, Position, Quote
    from app.redaction import purge_inquiry
    from app.state_machine import create_inquiry

    inquiry = create_inquiry(session, actor="worker:t",
                             sender_email="kunde@firma.example")
    session.add(Position(
        inquiry_id=inquiry.id, line_no=1, quantity=5, unit="Stk",
        product_family="kugelhahn", specs={"dn": 25}, confidence={},
        free_text="Wie besprochen mit Herrn Mayer: 5 Kugelhähne DN25"))
    session.add(Clarification(
        inquiry_id=inquiry.id, round_no=1, missing_fields=[],
        draft_email="Sehr geehrter Herr Mayer, zu Ihrer Anfrage ..."))
    quote = Quote(inquiry_id=inquiry.id, version=1,
                  total_net=Decimal("100.00"))
    session.add(quote)
    session.flush()
    session.add(FollowUp(
        quote_id=quote.id, touch_no=1,
        due_at=datetime.now(timezone.utc) + timedelta(days=3),
        draft_email="Sehr geehrter Herr Mayer, wir möchten nachfragen ..."))
    session.flush()

    purge_inquiry(session, inquiry.id)
    session.flush()

    position = session.execute(select(Position).where(
        Position.inquiry_id == inquiry.id)).scalars().one()
    clarification = session.execute(select(Clarification).where(
        Clarification.inquiry_id == inquiry.id)).scalars().one()
    followup = session.execute(select(FollowUp).where(
        FollowUp.quote_id == quote.id)).scalars().one()

    assert position.free_text is None
    assert clarification.draft_email is None
    assert followup.draft_email is None
    assert position.specs == {"dn": 25}      # technical values survive
    session.rollback()


def test_retention_scrub_blanks_reviewer_free_text(session):
    """Review finds: a round's free-text questions (missing_fields) and
    the reviewer notes outlived the retention scrub — only the draft
    built from the questions was blanked. Past the window both go; the
    entries keep kind/origin, the note rows get their redacted_at."""
    from app.models import Clarification, ReviewerNote
    from app.review import add_reviewer_note
    from app.state_machine import create_inquiry
    secret = "Hauptstr. 12 z. Hd. Herr Huber, Tel. 0664 1234567"

    def inquiry_with_free_text(created_at):
        inquiry = create_inquiry(session, actor="worker:t",
                                 sender_email=f"{MARK}-k@example.com")
        inquiry.created_at = created_at
        session.add(Clarification(
            inquiry_id=inquiry.id, round_no=1, status="sent",
            draft_email=f"Lieferung an {secret}?",
            missing_fields=[
                {"line_no": 1, "field": "pn", "kind": "missing",
                 "origin": "reviewer"},
                {"kind": "question", "text": f"Lieferung an {secret}?",
                 "origin": "reviewer"}]))
        note_id = add_reviewer_note(session, inquiry.id, "outcome",
                                    "chef@example.com", secret)
        session.flush()
        return inquiry, uuid.UUID(note_id)

    old, old_note = inquiry_with_free_text(OLD)
    fresh, fresh_note = inquiry_with_free_text(datetime.now(timezone.utc))
    stats = retention_scrub(session)
    session.flush()
    assert stats["questions"] >= 1 and stats["notes"] >= 1

    def state(inquiry, note_id):
        clarification = session.execute(select(Clarification).where(
            Clarification.inquiry_id == inquiry.id)).scalar_one()
        session.refresh(clarification)
        note = session.get(ReviewerNote, note_id)
        session.refresh(note)
        return clarification, note

    clarification, note = state(old, old_note)
    assert secret not in str(clarification.missing_fields)
    assert clarification.missing_fields[1] == {
        "kind": "question", "text": None, "origin": "reviewer"}
    assert clarification.missing_fields[0]["field"] == "pn"
    assert note.text is None and note.redacted_at is not None
    clarification, note = state(fresh, fresh_note)       # window kept
    assert secret in str(clarification.missing_fields)
    assert note.text == secret and note.redacted_at is None

    again = retention_scrub(session)                     # idempotent
    assert again["questions"] == 0 and again["notes"] == 0


# ------------------------------------------- shadow lines + contacts

def _shadow_line(session, customer_ref, day, created_at=None):
    from decimal import Decimal

    from app.models import ShadowQuoteLine
    line = ShadowQuoteLine(
        import_run=uuid.uuid4(), source_filename=f"{MARK}.csv",
        source_sha256=uuid.uuid4().hex, row_no=2, customer_ref=customer_ref,
        inquiry_date=day, article_no="A1", quantity=Decimal("2"),
        unit_price=Decimal("10.00"), sent_at=datetime.now(timezone.utc),
        sent_at_precision="minute")
    if created_at is not None:
        line.created_at = created_at
    session.add(line)
    session.flush()
    return line


def _vienna_day(moment):
    from zoneinfo import ZoneInfo
    return moment.astimezone(ZoneInfo("Europe/Vienna")).date()


def test_purge_blanks_shadow_lines_naming_the_customer(session):
    """Review find: the shadow import takes the customer's e-mail
    address as customer_ref (resolved against inquiry.sender_email); the
    purge blanked the inquiry's copy and left this one next to date,
    article and price. Now every line resolving to the inquiry or naming
    its address is blanked — and still pairs with the inquiry in the
    report through its id."""
    from app import shadow
    from app.state_machine import create_inquiry
    email = f"{MARK}-huber-{uuid.uuid4().hex[:8]}@gmx.at"
    inquiry = create_inquiry(session, actor="worker:t", sender_email=email)
    session.flush()
    today = _vienna_day(inquiry.created_at)
    same_day = _shadow_line(session, email.upper(), today)
    other_day = _shadow_line(session, email, today - timedelta(days=40))
    stranger = _shadow_line(session, f"{MARK}-x@firma.example", today)
    assert shadow.resolve(session, same_day) == (inquiry.id, None)

    stats = purge_inquiry(session, inquiry.id)
    assert stats["shadow_lines"] == 2
    for line in (same_day, other_day):
        session.refresh(line)
        assert line.customer_ref is None and line.redacted_at is not None
    assert same_day.inquiry_ref == str(inquiry.id)    # still pairs
    assert shadow.resolve(session, same_day) == (inquiry.id, None)
    assert other_day.inquiry_ref is None               # never resolved
    session.refresh(stranger)
    assert stranger.customer_ref == f"{MARK}-x@firma.example"
    assert stranger.redacted_at is None


def test_retention_scrub_blanks_old_shadow_references(session):
    from app.state_machine import create_inquiry
    email = f"{MARK}-alt-{uuid.uuid4().hex[:8]}@gmx.at"
    inquiry = create_inquiry(session, actor="worker:t", sender_email=email)
    inquiry.created_at = OLD
    old = _shadow_line(session, email, _vienna_day(OLD), created_at=OLD)
    fresh = _shadow_line(session, f"{MARK}-neu@firma.example",
                         _vienna_day(datetime.now(timezone.utc)))
    stats = retention_scrub(session)
    assert stats["shadow_lines"] >= 1
    session.refresh(old)
    session.refresh(fresh)
    assert old.customer_ref is None and old.redacted_at is not None
    # resolved BEFORE the scrub blanked inquiry.sender_email
    assert old.inquiry_ref == str(inquiry.id)
    assert fresh.customer_ref is not None and fresh.redacted_at is None
    assert retention_scrub(session)["shadow_lines"] == 0   # idempotent


def test_contact_purge_erases_the_contact_person(session):
    """Review find: customer_contact (name + exact address) had no
    Art.-17 path — after purging every inquiry of the person the row
    stayed and kept binding their future mail to the customer."""
    from app.intake import match_customer
    from app.models import Customer, CustomerContact
    from app.redaction import purge_contact
    from app.state_machine import create_inquiry
    email = f"{MARK}-hans-{uuid.uuid4().hex[:8]}@gmx.at"
    customer = Customer(name=f"{MARK} Huber Installationen")
    session.add(customer)
    session.flush()
    session.add(CustomerContact(customer_id=customer.id, email=email,
                                name="Hans Huber"))
    own = create_inquiry(session, actor="worker:t", sender_email=email)
    session.add(InboundMessage(inquiry_id=own.id, sender_email=email,
                               body_text="Grüße, Hans Huber"))
    colleague = create_inquiry(session, actor="worker:t",
                               sender_email=f"{MARK}-kollege@gmx.at")
    session.add(InboundMessage(inquiry_id=colleague.id, sender_email=email,
                               body_text="Ergänzung von Hans"))
    line = _shadow_line(session, email,
                        _vienna_day(datetime.now(timezone.utc)))
    session.flush()
    assert match_customer(session, email).basis == "kontakt"

    stats = purge_contact(session, email.upper())
    assert stats["inquiries"] == 1 and stats["contacts"] == 1
    assert stats["other_inquiries"] == [str(colleague.id)]  # listed only
    session.expire_all()
    assert session.execute(select(CustomerContact).where(
        CustomerContact.email == email)).first() is None
    assert match_customer(session, email).customer is None
    assert session.get(Inquiry, own.id).sender_email is None
    assert session.get(Inquiry, colleague.id).sender_email is not None
    assert session.get(type(line), line.id).customer_ref is None
    with pytest.raises(ValueError):
        purge_contact(session, "kein-absender")


def test_contact_purge_cli(capsys):
    from scripts.redact import main
    assert main(["--contact", f"{MARK}-niemand-{uuid.uuid4().hex}"
                              f"@nirgends.example"]) == 0
    assert "keine Daten" in capsys.readouterr().out
    assert main(["--contact", "keine-adresse"]) == 2
