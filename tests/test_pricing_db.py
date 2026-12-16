"""Pricing foundations against the real DB and the seeded catalog, through
the real workers: Rabattgruppe conditions replacing the Stammrabatt,
floor_margin rules overriding the default floor (guard only), the
discount-history alert from the customer's SENT quotes, overrides keeping
their rule-resolved floor, and the review bundle naming why a position
has no quote line. Every test uses a fresh customer, so its rules cannot
touch another test's prices. Auto-skips without a database."""

import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from app.models import CatalogProduct, Customer, Position, PriceRule, Quote, QuoteLine
from app.state_machine import S, create_inquiry, transition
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

KLAPPE = {"dn": 100, "pn": 16, "werkstoff": "GGG40", "anschluss": "wafer"}


@pytest.fixture()
def session(monkeypatch):
    import app.workers.queue as q
    monkeypatch.setattr(q, "enqueue", lambda *a, **k: None)
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


def customer_with(session, *rules):
    customer = Customer(name=f"Preis-Test {uuid.uuid4().hex[:6]}",
                        erp_customer_no=f"P{uuid.uuid4().hex[:8]}")
    session.add(customer)
    session.flush()
    for name, rule_type, params in rules:
        session.add(PriceRule(name=name, rule_type=rule_type, params=params,
                              customer_id=customer.id))
    session.commit()
    return customer


def priced_line(session, customer, specs=KLAPPE, qty=5):
    inquiry = create_inquiry(
        session, actor="worker:test", customer_id=customer.id,
        sender_email=f"p@{uuid.uuid4().hex[:8]}-pricing.example")
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING):
        transition(session, inquiry, to, actor="worker:test")
    session.add(Position(inquiry_id=inquiry.id, line_no=1, quantity=qty,
                         unit="Stk", product_family="absperrklappe",
                         specs=specs, confidence={}))
    session.commit()
    run_matching(str(inquiry.id))
    run_pricing(str(inquiry.id))
    session.expire_all()
    quote = session.execute(select(Quote).where(
        Quote.inquiry_id == inquiry.id)).scalars().one()
    (line,) = session.execute(select(QuoteLine).where(
        QuoteLine.quote_id == quote.id)).scalars().all()
    return inquiry, line


def test_rabattgruppe_replaces_stammrabatt_through_the_worker(session):
    customer = customer_with(
        session,
        ("Stammrabatt", "customer_discount", {"discount_pct": 12}),
        ("RG AKG", "rabattgruppe_discount",
         {"rabattgruppe": "AKG", "discount_pct": 30}))
    _, line = priced_line(session, customer)
    assert line.discount_pct == Decimal("30.00")
    note = line.applied_rules["rules"][0]["note"]
    assert note == "Rabattgruppe AKG: 30 % ersetzt Stammrabatt 12 %"
    # the Edelstahl group has no condition -> Stammrabatt
    _, other = priced_line(session, customer,
                           specs={**KLAPPE, "werkstoff": "1.4408"})
    assert other.discount_pct == Decimal("12.00")


def test_floor_margin_rule_guards_without_repricing(session):
    # seed cost = 62 % of list -> margin 38 %; a 45 % customer floor fires
    customer = customer_with(
        session, ("Mindestmarge Key Account", "floor_margin",
                  {"floor_pct": 45}))
    _, line = priced_line(session, customer)
    (alert,) = [a for a in line.applied_rules["alerts"]
                if a["kind"] == "margin_floor"]
    assert alert["floor_pct"] == 45.0
    assert alert["floor_source"] == "Mindestmarge Key Account"
    assert line.discount_pct == 0              # never re-priced


def test_override_keeps_the_rule_resolved_floor(session):
    from app.review import override_line
    customer = customer_with(
        session, ("Floor 30", "floor_margin", {"floor_pct": 30}))
    inquiry, line = priced_line(session, customer)
    assert not [a for a in line.applied_rules["alerts"]
                if a["kind"] == "margin_floor"]          # 38 % >= 30 %
    # 15 % off -> margin 27 %: under the customer's 30 %, over the 15 %
    # default — the override must be judged against the RULE floor
    override_line(session, line.id, "discount_pct", "15", "chef@x.example")
    session.flush()
    latest = session.execute(select(Quote).where(
        Quote.inquiry_id == inquiry.id).order_by(Quote.version.desc())
    ).scalars().first()
    (new_line,) = session.execute(select(QuoteLine).where(
        QuoteLine.quote_id == latest.id)).scalars().all()
    (alert,) = [a for a in new_line.applied_rules["alerts"]
                if a["kind"] == "margin_floor"]
    assert alert["floor_pct"] == 30.0 and alert["floor_source"] == "Floor 30"


def _sent(session, customer, product, pct, days_ago, inquiry=None,
          version=1, status="sent", sent=True):
    if inquiry is None:
        inquiry = create_inquiry(
            session, actor="worker:test", customer_id=customer.id,
            sender_email=f"h@{uuid.uuid4().hex[:8]}-history.example")
        session.add(Position(inquiry_id=inquiry.id, line_no=1,
                             quantity=5, unit="Stk", specs={},
                             confidence={}))
        session.flush()
    position = session.execute(select(Position).where(
        Position.inquiry_id == inquiry.id)).scalars().one()
    quote = Quote(inquiry_id=inquiry.id, version=version, status=status,
                  sent_at=(datetime.now(timezone.utc)
                           - timedelta(days=days_ago)) if sent else None)
    session.add(quote)
    session.flush()
    net = (product.list_price * (1 - Decimal(pct) / 100)).quantize(
        Decimal("0.01"))
    session.add(QuoteLine(quote_id=quote.id, position_id=position.id,
                          product_id=product.id, quantity=5,
                          unit_price=product.list_price,
                          discount_pct=Decimal(pct), line_total=net * 5))
    session.flush()
    return inquiry


def test_discount_history_alert_from_sent_quotes(session):
    customer = customer_with(
        session, ("Stammrabatt", "customer_discount", {"discount_pct": 12}))
    product = session.execute(select(CatalogProduct).where(
        CatalogProduct.article_no == "AK-100-16-GGG40")).scalars().first()
    _sent(session, customer, product, 8, 10)
    _sent(session, customer, product, 8, 20)
    # a negotiation: v1 sent at 25 %, then v2 sent at 8 % -> only v2 counts
    negotiated = _sent(session, customer, product, 25, 32)
    _sent(session, customer, product, 8, 30, inquiry=negotiated, version=2)
    # a draft never reached the customer: not history
    _sent(session, customer, product, 40, 1, sent=False, status="draft")
    session.commit()

    _, line = priced_line(session, customer)
    (alert,) = [a for a in line.applied_rules["alerts"]
                if a["kind"] == "discount_history"]
    assert alert["note"] == ("Kunde erhielt zuletzt 3× 8 % (dieser Artikel)"
                             " — aktuell 12 %")
    assert alert["basis"] == "article"
    assert line.discount_pct == Decimal("12.00")        # flag, never re-price


def test_history_never_crosses_customers_and_needs_a_customer(session):
    from app.quoting import customer_history
    a = customer_with(session)
    b = customer_with(session)
    product = session.execute(select(CatalogProduct).where(
        CatalogProduct.article_no == "AK-100-16-GGG40")).scalars().first()
    _sent(session, a, product, 8, 3)
    session.commit()
    assert customer_history(session, b.id, uuid.uuid4()) == []
    assert customer_history(session, None, uuid.uuid4()) == []
    (entry,) = customer_history(session, a.id, uuid.uuid4())
    assert entry.pct == Decimal("8.00") and entry.rabattgruppe == "AKG"


def test_review_bundle_names_why_a_position_is_unpriced(session):
    from app.review import review_bundle
    customer = customer_with(session)
    inquiry = create_inquiry(
        session, actor="worker:test", customer_id=customer.id,
        sender_email=f"u@{uuid.uuid4().hex[:8]}-unpriced.example")
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING):
        transition(session, inquiry, to, actor="worker:test")
    session.add(Position(inquiry_id=inquiry.id, line_no=1, quantity=None,
                         unit="Stk", product_family="absperrklappe",
                         specs=KLAPPE, confidence={}))
    session.commit()
    run_matching(str(inquiry.id))
    run_pricing(str(inquiry.id))
    session.expire_all()
    (position,) = review_bundle(session, inquiry.id)["positions"]
    assert position["line"] is None
    assert [a["kind"] for a in position["pricing_alerts"]] == [
        "quantity_missing"]
