"""The matching->pricing->in_review chain against the real DB and seeded
catalog: candidates recorded with reasoning, quote versioned with
transparent lines, unmatched positions honestly unpriced, alerts in the
event detail. Auto-skips without a database."""

import uuid

import pytest
from sqlalchemy import select, text

from app.models import (
    Inquiry,
    InquiryEvent,
    MatchCandidate,
    Position,
    Quote,
    QuoteLine,
)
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


@pytest.fixture()
def session(monkeypatch):
    import app.workers.queue as q
    monkeypatch.setattr(q, "enqueue", lambda *a, **k: None)
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


def matching_inquiry(session, positions, customer_id=None):
    inq = create_inquiry(
        session, actor="worker:test", customer_id=customer_id,
        sender_email=f"q@{uuid.uuid4().hex[:8]}-quote.example")
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING):
        transition(session, inq, to, actor="worker:test")
    for line_no, (family, specs, qty) in enumerate(positions, start=1):
        session.add(Position(inquiry_id=inq.id, line_no=line_no,
                             quantity=qty, unit="Stk",
                             product_family=family, specs=specs,
                             confidence={}))
    session.commit()
    return inq.id


def test_full_quote_flow_with_unmatched_position(session):
    iid = matching_inquiry(session, [
        ("absperrklappe", {"dn": 100, "pn": 16, "werkstoff": "GGG40",
                           "anschluss": "wafer"}, 5),
        ("kugelhahn", {"dn": 25, "pn": 63, "werkstoff": "1.4408"}, 2),
    ])
    run_matching(str(iid))
    run_pricing(str(iid))
    session.expire_all()

    assert session.get(Inquiry, iid).status == "in_review"

    positions = session.execute(select(Position).where(
        Position.inquiry_id == iid).order_by(Position.line_no)
    ).scalars().all()
    chosen = session.execute(select(MatchCandidate).where(
        MatchCandidate.position_id == positions[0].id,
        MatchCandidate.chosen)).scalars().one()
    assert chosen.layer == "attribute" and "dn=100" in chosen.reasoning

    (quote,) = session.execute(select(Quote).where(
        Quote.inquiry_id == iid)).scalars().all()
    assert quote.version == 1 and quote.status == "draft"
    lines = session.execute(select(QuoteLine).where(
        QuoteLine.quote_id == quote.id)).scalars().all()
    # PN63 position has no exact product: fuzzy proposals price rank-1
    # but stay flagged as unchosen in the line's transparency record
    assert len(lines) in (1, 2)
    line1 = next(ln for ln in lines if ln.position_id == positions[0].id)
    assert line1.discount_pct == 0  # no customer linked -> no Stammrabatt
    assert line1.applied_rules["match"]["chosen"] is True

    review_event = session.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == iid,
        InquiryEvent.to_state == "in_review")).scalars().one()
    assert review_event.detail["quote_version"] == 1


def test_customer_discount_and_alert_flow(session):
    from app.models import Customer
    (customer,) = [c for c in session.execute(select(Customer)).scalars()
                   if c.erp_customer_no == "10023"][:1] or [None]
    assert customer is not None, "seed customer missing — run make seed"
    iid = matching_inquiry(session, [
        ("absperrklappe", {"dn": 50, "pn": 16, "werkstoff": "1.4408",
                           "anschluss": "wafer"}, 20),
    ], customer_id=customer.id)
    run_matching(str(iid))
    run_pricing(str(iid))
    session.expire_all()

    (quote,) = session.execute(select(Quote).where(
        Quote.inquiry_id == iid)).scalars().all()
    (line,) = session.execute(select(QuoteLine).where(
        QuoteLine.quote_id == quote.id)).scalars().all()
    assert line.discount_pct == 12  # seeded Stammkunden-Rabatt applied
    assert line.applied_rules["rules"][0]["rule"] == "Stammkunden-Rabatt Bauhaus"
    assert quote.total_net == line.line_total


def test_quote_versioning_is_insert_only(session):
    iid = matching_inquiry(session, [
        ("absperrklappe", {"dn": 80, "pn": 16, "werkstoff": "GGG40",
                           "anschluss": "wafer"}, 3),
    ])
    run_matching(str(iid))
    run_pricing(str(iid))
    # a revision round: back through the pipeline states legally
    session.expire_all()
    inq = session.get(Inquiry, iid)
    transition(session, inq, S.AWAITING_CLARIFICATION, actor="r@x.example")
    for to in (S.EXTRACTING, S.GAP_CHECK, S.MATCHING, S.PRICING):
        transition(session, inq, to, actor="worker:test")
    session.commit()
    run_pricing(str(iid))
    session.expire_all()
    versions = [q.version for q in session.execute(select(Quote).where(
        Quote.inquiry_id == iid).order_by(Quote.version)).scalars()]
    assert versions == [1, 2]  # superseded by INSERT, never mutated


def test_missing_quantity_is_never_invented_as_one(session):
    """Extraction's quantity is optional and gap_check never asks for it,
    so None reaches quoting. It used to become a firm '1 Stk' line in the
    customer's quote — flag-never-guess at the last mile."""
    from app.quoting import build_quote
    iid = matching_inquiry(session, [
        ("absperrklappe", {"dn": 100, "pn": 16, "werkstoff": "GGG40",
                           "anschluss": "wafer"}, None),
    ])
    run_matching(str(iid))
    session.expire_all()
    inq = session.get(Inquiry, iid)
    quote, alerts, unpriced = build_quote(session, inq)

    assert unpriced == [1]
    assert [a["kind"] for a in alerts] == ["quantity_missing"]
    lines = session.execute(select(QuoteLine).where(
        QuoteLine.quote_id == quote.id)).scalars().all()
    assert lines == []


def test_reviewer_overrides_survive_a_later_edit(session):
    """Every edit rebuilds the quote from the rules. Without carrying the
    stored overrides forward, overriding line B silently reverted line A's
    manually negotiated price back to list."""
    from decimal import Decimal

    from app.review import override_line
    iid = matching_inquiry(session, [
        ("absperrklappe", {"dn": 100, "pn": 16, "werkstoff": "GGG40",
                           "anschluss": "wafer"}, 5),
        ("absperrklappe", {"dn": 80, "pn": 16, "werkstoff": "GGG40",
                           "anschluss": "wafer"}, 4),
    ])
    run_matching(str(iid))
    run_pricing(str(iid))
    session.expire_all()

    quote = session.execute(select(Quote).where(Quote.inquiry_id == iid)
                            .order_by(Quote.version.desc())).scalars().first()
    lines = {ln.position_id: ln for ln in session.execute(select(QuoteLine).where(
        QuoteLine.quote_id == quote.id)).scalars()}
    positions = session.execute(select(Position).where(
        Position.inquiry_id == iid).order_by(Position.line_no)).scalars().all()
    line_a, line_b = lines[positions[0].id], lines[positions[1].id]

    override_line(session, line_a.id, "unit_price", "90.00", "chef@x.example")
    session.flush()
    override_line(session, line_b.id, "discount_pct", "5", "chef@x.example")
    session.flush()

    latest = session.execute(select(Quote).where(Quote.inquiry_id == iid)
                             .order_by(Quote.version.desc())).scalars().first()
    final = {ln.position_id: ln for ln in session.execute(select(QuoteLine).where(
        QuoteLine.quote_id == latest.id)).scalars()}
    assert final[positions[0].id].unit_price == Decimal("90.00")   # kept
    assert final[positions[1].id].discount_pct == Decimal("5")


def test_override_is_guarded_like_an_engine_price(session):
    """An override is the price the customer actually pays, so the margin
    floor must judge it. It used to bypass both guards and carry the
    engine's stale alerts instead."""
    from app.review import override_line
    iid = matching_inquiry(session, [
        ("absperrklappe", {"dn": 100, "pn": 16, "werkstoff": "GGG40",
                           "anschluss": "wafer"}, 5),
    ])
    run_matching(str(iid))
    run_pricing(str(iid))
    session.expire_all()
    quote = session.execute(select(Quote).where(Quote.inquiry_id == iid)
                            .order_by(Quote.version.desc())).scalars().first()
    (line,) = session.execute(select(QuoteLine).where(
        QuoteLine.quote_id == quote.id)).scalars().all()

    override_line(session, line.id, "unit_price", "9.90", "chef@x.example")
    session.flush()
    latest = session.execute(select(Quote).where(Quote.inquiry_id == iid)
                             .order_by(Quote.version.desc())).scalars().first()
    (new_line,) = session.execute(select(QuoteLine).where(
        QuoteLine.quote_id == latest.id)).scalars().all()
    kinds = [a["kind"] for a in new_line.applied_rules["alerts"]]
    assert "margin_floor" in kinds


def test_quote_mail_arithmetic_reconciles(session):
    """Einzelpreis x Menge must equal Gesamt in the mail the customer
    reads: the list price used to be labelled 'inkl. Rabatt'."""
    from decimal import Decimal

    from app.models import Customer
    from app.quoting import quote_email_body
    (customer,) = [c for c in session.execute(select(Customer)).scalars()
                   if c.erp_customer_no == "10023"][:1] or [None]
    iid = matching_inquiry(session, [
        ("absperrklappe", {"dn": 50, "pn": 16, "werkstoff": "1.4408",
                           "anschluss": "wafer"}, 20),
    ], customer_id=customer.id)
    run_matching(str(iid))
    run_pricing(str(iid))
    session.expire_all()
    inq = session.get(Inquiry, iid)
    quote = session.execute(select(Quote).where(Quote.inquiry_id == iid)
                            .order_by(Quote.version.desc())).scalars().first()
    (line,) = session.execute(select(QuoteLine).where(
        QuoteLine.quote_id == quote.id)).scalars().all()
    body = quote_email_body(session, inq, quote)

    net_unit = (line.unit_price * (1 - line.discount_pct / 100)
                ).quantize(Decimal("0.01"))
    assert net_unit * line.quantity == line.line_total
    from app.quoting import fmt_money_de
    # the price actually charged, in German notation ('871,20 EUR')
    assert f"{fmt_money_de(net_unit)} EUR" in body
    assert f"{net_unit} EUR" not in body
    assert f"Gesamtsumme netto: {fmt_money_de(quote.total_net)} EUR" in body
    assert "inkl." not in body                  # never mislabel list price


def test_override_is_priced_as_stored_and_unchanged_ok_confirms(session):
    """Review finds: a 12.345 override was priced as typed but stored as
    12.35 (stored figures no longer produced the stored total), and the
    UI's unchanged OK (a stored 12.00 sent back as 12) was logged as a
    price correction ('12.00' vs '12')."""
    from decimal import Decimal

    from app.export import export_rows
    from app.models import Correction
    from app.pricing import net_unit_price
    from app.quoting import fmt_money_de, quote_email_body
    from app.review import ReviewError, override_line
    iid = matching_inquiry(session, [
        ("absperrklappe", {"dn": 100, "pn": 16, "werkstoff": "GGG40",
                           "anschluss": "wafer"}, 7),
    ])
    run_matching(str(iid))
    run_pricing(str(iid))
    session.expire_all()

    def latest_line():
        quote = session.execute(
            select(Quote).where(Quote.inquiry_id == iid)
            .order_by(Quote.version.desc())).scalars().first()
        (line,) = session.execute(select(QuoteLine).where(
            QuoteLine.quote_id == quote.id)).scalars().all()
        return quote, line

    _, line = latest_line()
    override_line(session, line.id, "discount_pct", 12.345, "chef@x.example")
    session.flush()
    session.expire_all()
    quote, line = latest_line()
    assert line.discount_pct == Decimal("12.35")
    assert line.applied_rules["override"] == {"discount_pct": 12.35}
    net = net_unit_price(line.unit_price, line.discount_pct)
    assert line.line_total == net * 7
    (row,) = export_rows(session, session.get(Inquiry, iid), quote)
    assert row["net_unit_price"] * row["quantity"] == row["line_total"]
    body = quote_email_body(session, session.get(Inquiry, iid), quote)
    assert (f"= {fmt_money_de(net)} EUR/Stk — Gesamt "
            f"{fmt_money_de(line.line_total)} EUR") in body

    # the reviewer opens both prompts and presses OK unchanged: the UI
    # sends the numbers back as JSON (12.35 -> 12.35, 225.00 -> 225)
    unit = line.unit_price
    override_line(session, line.id, "discount_pct",
                  float(line.discount_pct), "chef@x.example")
    session.flush()
    _, line = latest_line()
    whole = int(unit) if unit == unit.to_integral_value() else float(unit)
    override_line(session, line.id, "unit_price", whole, "chef@x.example")
    session.flush()
    rows = session.execute(select(Correction).where(
        Correction.inquiry_id == iid, Correction.entity == "quote_line")
        .order_by(Correction.created_at, Correction.id)).scalars().all()
    assert [(r.field, r.confirmed) for r in rows] == [
        ("discount_pct", False), ("discount_pct", True),
        ("unit_price", True)]
    assert rows[1].old_value == rows[1].new_value == "12.35"

    # a value that rounds to nothing is refused, never stored as 0,00
    _, line = latest_line()
    with pytest.raises(ReviewError) as exc:
        override_line(session, line.id, "unit_price", "0.004",
                      "chef@x.example")
    assert exc.value.status == 422
    for bad in ("NaN", "Infinity", True, "12,5"):
        with pytest.raises(ReviewError):
            override_line(session, line.id, "discount_pct", bad,
                          "chef@x.example")
