"""'Wie letztes Mal' (M1/I6): references_previous from extraction is
resolved DETERMINISTICALLY to the customer's (else the exact sender's)
most recent other inquiry with a quote SENT before this one arrived —
linked with an audit note, or flagged as not found. Idempotent, never a
guess. DB-backed; auto-skips without a database."""

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from app.models import (
    Customer,
    Inquiry,
    InquiryEvent,
    Position,
    Quote,
    QuoteLine,
)
from app.references import reference_view, resolve_reference
from app.state_machine import S, create_inquiry, transition

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

pytestmark = pytest.mark.skipif(not DB, reason="no database reachable")

NOW = datetime.now(timezone.utc)


@pytest.fixture()
def session():
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


def customer(session):
    c = Customer(name="Wie-letztes-Mal GmbH",
                 erp_customer_no=f"R-{uuid.uuid4().hex[:8]}")
    session.add(c)
    session.flush()
    return c


def quoted_inquiry(session, customer_id=None, sender=None, sent_at=None,
                   versions=((1, True),), created_at=None):
    """A past inquiry with quote versions [(version, sent?)]."""
    inquiry = create_inquiry(session, actor="worker:t",
                             sender_email=sender or "alt@kunde.example",
                             customer_id=customer_id)
    if created_at is not None:
        inquiry.created_at = created_at
    position = Position(inquiry_id=inquiry.id, line_no=1,
                        quantity=Decimal(20), unit="Stk",
                        product_family="absperrklappe",
                        specs={"dn": 50}, confidence={})
    session.add(position)
    session.flush()
    quotes = []
    for version, sent in versions:
        quote = Quote(inquiry_id=inquiry.id, version=version,
                      status="sent" if sent else "draft",
                      total_net=Decimal("1234.50"),
                      sent_at=(sent_at or NOW - timedelta(days=30))
                      + timedelta(minutes=version) if sent else None)
        session.add(quote)
        session.flush()
        session.add(QuoteLine(quote_id=quote.id, position_id=position.id,
                              quantity=Decimal(20),
                              unit_price=Decimal("61.73"),
                              discount_pct=Decimal("12.00"),
                              line_total=Decimal("1234.50")))
        quotes.append(quote)
    session.flush()
    return inquiry, quotes


def new_inquiry(session, customer_id=None, sender="neu@kunde.example",
                references_previous=True):
    inquiry = create_inquiry(session, actor="worker:intake",
                             sender_email=sender, customer_id=customer_id)
    transition(session, inquiry, S.PARSING, actor="worker:parsing")
    transition(session, inquiry, S.EXTRACTING, actor="worker:parsing")
    transition(session, inquiry, S.GAP_CHECK, actor="worker:extraction",
               detail={"positions": 1,
                       "references_previous": references_previous})
    return inquiry


def reference_events(session, inquiry):
    return [e.detail for e in session.execute(
        select(InquiryEvent).where(InquiryEvent.inquiry_id == inquiry.id,
                                   InquiryEvent.actor == "worker:gap_check")
    ).scalars() if (e.detail or {}).get("reference")]


def test_links_the_customers_most_recent_sent_quote(session):
    c = customer(session)
    older, _ = quoted_inquiry(session, c.id, sent_at=NOW - timedelta(days=60))
    latest, quotes = quoted_inquiry(session, c.id,
                                    sent_at=NOW - timedelta(days=10),
                                    versions=((1, True), (2, True),
                                              (3, False)))
    quoted_inquiry(session, None, sender="fremd@other.example",
                   sent_at=NOW - timedelta(days=1))       # other customer
    inquiry = new_inquiry(session, c.id)

    detail = resolve_reference(session, inquiry)
    assert inquiry.references_inquiry_id == latest.id
    reference = detail["reference"]
    assert reference["status"] == "linked" and reference["basis"] == "kunde"
    assert reference["quote_version"] == 2          # latest SENT version
    assert reference["note"].startswith(
        f"Bezug auf Anfrage {str(latest.id)[:8]} vom ")
    assert reference["note"].endswith("(Angebot v2)")
    # idempotent: a linked inquiry is never re-linked or re-logged
    assert resolve_reference(session, inquiry) is None
    assert len(reference_events(session, inquiry)) == 1


def test_quote_sent_after_this_inquiry_arrived_is_not_last_time(session):
    c = customer(session)
    inquiry = new_inquiry(session, c.id)
    quoted_inquiry(session, c.id, sent_at=NOW + timedelta(days=1))
    detail = resolve_reference(session, inquiry)
    assert detail["reference"]["status"] == "none_found"


def test_unsent_quotes_and_itself_never_count(session):
    c = customer(session)
    quoted_inquiry(session, c.id, versions=((1, False),))
    inquiry = new_inquiry(session, c.id)
    session.add(Quote(inquiry_id=inquiry.id, version=1, status="sent",
                      sent_at=NOW - timedelta(days=400)))
    session.flush()
    detail = resolve_reference(session, inquiry)
    assert detail["reference"]["status"] == "none_found"
    assert detail["reference"]["note"] == \
        "Bezug auf frühere Anfrage, aber keine gefunden"
    # the flag is not repeated on every clarification round
    assert resolve_reference(session, inquiry) is None
    assert len(reference_events(session, inquiry)) == 1


def test_without_customer_the_exact_sender_address_is_the_basis(session):
    address = f"meier-{uuid.uuid4().hex[:6]}@gmx.at"
    previous, _ = quoted_inquiry(session, None, sender=address)
    quoted_inquiry(session, None, sender=f"x-{uuid.uuid4().hex[:6]}@gmx.at",
                   sent_at=NOW - timedelta(days=1))  # same domain != same
    inquiry = new_inquiry(session, None, sender=address.upper())
    detail = resolve_reference(session, inquiry)
    assert detail["reference"]["basis"] == "absender"
    assert inquiry.references_inquiry_id == previous.id


def test_nothing_to_search_by_is_said_out_loud(session):
    inquiry = new_inquiry(session, None, sender=None)
    detail = resolve_reference(session, inquiry)
    assert detail["reference"]["status"] == "none_found"
    assert "kein Kunde/Absender" in detail["reference"]["note"]


def test_a_new_search_basis_searches_again(session):
    """Phone capture without sender: none found. Once the reviewer fills
    in the sender and a customer binds, the next round must search —
    the earlier flag was about a different basis."""
    c = customer(session)
    previous, _ = quoted_inquiry(session, c.id)
    inquiry = new_inquiry(session, None, sender=None)
    assert resolve_reference(session, inquiry)["reference"]["basis"] is None
    assert resolve_reference(session, inquiry) is None       # same basis
    inquiry.customer_id = c.id
    session.flush()
    detail = resolve_reference(session, inquiry)
    assert detail["reference"]["status"] == "linked"
    assert inquiry.references_inquiry_id == previous.id


def test_no_reference_requested_writes_nothing(session):
    c = customer(session)
    quoted_inquiry(session, c.id)
    inquiry = new_inquiry(session, c.id, references_previous=False)
    assert resolve_reference(session, inquiry) is None
    assert inquiry.references_inquiry_id is None


def test_ties_break_deterministically(session):
    c = customer(session)
    same = NOW - timedelta(days=5)
    a, _ = quoted_inquiry(session, c.id, sent_at=same)
    b, _ = quoted_inquiry(session, c.id, sent_at=same)
    expected = min(a.id, b.id)
    for _ in range(2):
        inquiry = new_inquiry(session, c.id)
        resolve_reference(session, inquiry)
        assert inquiry.references_inquiry_id == expected


def test_reference_view_shows_the_old_quote_read_only(session):
    c = customer(session)
    previous, quotes = quoted_inquiry(session, c.id)
    inquiry = new_inquiry(session, c.id)
    resolve_reference(session, inquiry)
    view = reference_view(session, inquiry)
    assert view["status"] == "linked"
    assert view["inquiry_id"] == str(previous.id)
    assert view["quote"]["version"] == 1
    (line,) = view["quote"]["lines"]
    assert line["line_no"] == 1 and line["unit_price"] == "61.73"
    assert line["line_total"] == "1234.50"

    lonely = new_inquiry(session, customer(session).id)
    resolve_reference(session, lonely)
    assert reference_view(session, lonely) == {
        "status": "none_found",
        "note": "Bezug auf frühere Anfrage, aber keine gefunden"}


def test_gap_check_stage_resolves_and_commits_the_reference(monkeypatch):
    """The hook: run_gap_check links right after extraction, inside the
    stage's own commit (here the clean -> matching path)."""
    import app.workers.queue as q
    from app.workers.gap_check import run_gap_check

    monkeypatch.setattr(q, "enqueue", lambda *a, **k: None)
    session = SessionLocal()
    try:
        c = customer(session)
        previous, _ = quoted_inquiry(session, c.id)
        inquiry = new_inquiry(session, c.id)
        session.add(Position(
            inquiry_id=inquiry.id, line_no=1, quantity=Decimal(5),
            unit="Stk", product_family="absperrklappe",
            specs={"dn": 50, "pn": 16, "werkstoff": "GGG40"},
            confidence={}))
        session.commit()
        iid, pid = inquiry.id, previous.id
    finally:
        session.close()

    run_gap_check(str(iid))

    session = SessionLocal()
    try:
        inquiry = session.get(Inquiry, iid)
        assert inquiry.status == "matching"
        assert inquiry.references_inquiry_id == pid
        assert len(reference_events(session, inquiry)) == 1
    finally:
        session.close()
