"""Price-rule loader for the conditions workshop (P7): the readable file
is validated as a whole before anything is written, mapped onto the
engine's rule types, diffed against the current rule versions, and
applied INSERT-only (changed rule = next version, the old row untouched).
Pure validation tests + DB-backed plan/apply tests on a fresh customer
(its rules cannot touch any other test's prices)."""

import pathlib
import uuid
from datetime import date, datetime, timezone
from decimal import Decimal

import pytest
from sqlalchemy import select, text

from scripts.import_price_rules import (
    RuleFileError,
    apply,
    load_rules_file,
    parse_rule,
    plan,
)

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

ROOT = pathlib.Path(__file__).resolve().parent.parent
CUSTOMERS = {"10023": ["cust-uuid"]}


def parsed(**kw):
    return parse_rule({"name": "R", "type": "discount", **kw}, 0, CUSTOMERS)


def test_file_types_map_onto_engine_rule_types():
    assert parsed(scope="all", discount_pct=12)["rule_type"] \
        == "customer_discount"
    rg = parsed(scope="rabattgruppe", rabattgruppe="AKE", discount_pct=35,
                customer="10023")
    assert rg["rule_type"] == "rabattgruppe_discount"
    assert rg["params"] == {"rabattgruppe": "AKE", "discount_pct": 35}
    assert rg["customer_id"] == "cust-uuid"
    fam = parsed(scope="family", family="Absperrklappen", discount_pct=12.5)
    assert fam["params"] == {"family": "absperrklappe", "discount_pct": 12.5}
    art = parsed(scope="article", article_no="AK-100-16-GGG40",
                 discount_pct=20)
    assert art["rule_type"] == "article_discount"
    staffel = parse_rule({"name": "S", "type": "quantity_break",
                          "scope": "family", "family": "kugelhahn",
                          "tiers": [{"min_qty": 50, "discount_pct": 5},
                                    {"min_qty": 10, "discount_pct": 3}]},
                         0, CUSTOMERS)
    assert staffel["params"]["tiers"] == [{"min_qty": 10, "discount_pct": 3},
                                          {"min_qty": 50, "discount_pct": 5}]
    floor = parse_rule({"name": "F", "type": "floor_margin", "floor_pct": 20,
                        "customer": "10023"}, 0, CUSTOMERS)
    assert floor["rule_type"] == "floor_margin"
    assert floor["params"] == {"floor_pct": 20}


@pytest.mark.parametrize("entry, message", [
    ({"type": "discount", "discount_pct": 5}, "'name' fehlt"),
    ({"name": "R", "type": "rabatt", "discount_pct": 5}, "'type'"),
    ({"name": "R", "type": "discount", "discount_pct": 100}, "außerhalb"),
    ({"name": "R", "type": "discount", "discount_pct": "viel"},
     "keine Zahl"),
    ({"name": "R", "type": "discount", "scope": "rabattgruppe",
      "rabattgruppe": 12, "discount_pct": 5}, "Anführungszeichen"),
    ({"name": "R", "type": "discount", "scope": "all", "family": "kugelhahn",
      "discount_pct": 5}, "passt nicht zu scope"),
    ({"name": "R", "type": "discount", "scope": "family",
      "family": "Wasserhahn", "discount_pct": 5}, "unbekannte Familie"),
    ({"name": "R", "type": "discount", "customer": "99999",
      "discount_pct": 5}, "nicht gefunden"),
    ({"name": "R", "type": "discount", "discount_pct": 5,
      "floor_pct": 20}, "passt nicht zu type"),
    ({"name": "R", "type": "quantity_break", "tiers": [
        {"min_qty": 10, "discount_pct": 3},
        {"min_qty": 10, "discount_pct": 5}]}, "doppelte Staffelmenge"),
    ({"name": "R", "type": "discount", "discount_pct": 5,
      "valid_from": "2026-12-31", "valid_to": "2026-10-01"}, "vor"),
    ({"name": "R", "type": "discount", "discount_pct": 5, "rabat": 1},
     "unbekannte Felder"),
])
def test_invalid_entries_are_rejected(entry, message):
    with pytest.raises(RuleFileError, match=message):
        parse_rule(entry, 0, CUSTOMERS)


def test_validity_days_are_inclusive_vienna_calendar_days():
    rule = parsed(discount_pct=5, valid_from=date(2026, 10, 1),
                  valid_to="2026-12-31")
    assert rule["valid_from"].astimezone(timezone.utc) == datetime(
        2026, 9, 30, 22, 0, tzinfo=timezone.utc)
    # 'gültig bis 31.12.' includes New Year's Eve until midnight Vienna
    assert rule["valid_to"].astimezone(timezone.utc) > datetime(
        2026, 12, 31, 22, 59, tzinfo=timezone.utc)
    assert rule["valid_to"].astimezone(timezone.utc) < datetime(
        2026, 12, 31, 23, 0, tzinfo=timezone.utc)


def test_example_file_parses():
    entries = load_rules_file(ROOT / "config" / "price_rules.example.yaml")
    rules = [parse_rule(e, i, CUSTOMERS) for i, e in enumerate(entries)]
    assert {r["rule_type"] for r in rules} == {
        "customer_discount", "rabattgruppe_discount", "family_discount",
        "quantity_break", "floor_margin"}


# ------------------------------------------------------------ DB-backed

def _customer(session):
    from app.models import Customer
    number = f"T{uuid.uuid4().hex[:8]}"
    customer = Customer(name=f"Testkunde {number}", erp_customer_no=number)
    session.add(customer)
    session.commit()
    return customer


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_plan_apply_is_versioned_and_insert_only():
    from app.models import PriceRule
    session = SessionLocal()
    try:
        customer = _customer(session)
        no = customer.erp_customer_no
        entries = [
            {"name": "Stamm", "customer": no, "type": "discount",
             "discount_pct": 12},
            {"name": "RG AKE", "customer": no, "type": "discount",
             "scope": "rabattgruppe", "rabattgruppe": "AKE",
             "discount_pct": 35},
        ]
        first = plan(session, entries)
        assert len(first["new"]) == 2 and not first["changed"]
        assert apply(session, first) == 2
        session.commit()

        # same file again: nothing to do
        again = plan(session, entries)
        assert len(again["unchanged"]) == 2 and not again["new"]
        assert apply(session, again) == 0

        # the workshop moves the RG condition to 33 %: v2, v1 untouched
        entries[1]["discount_pct"] = 33
        changed = plan(session, entries)
        ((rule, version, existing),) = changed["changed"]
        assert version == 2 and existing.params["discount_pct"] == 35
        apply(session, changed)
        session.commit()
        rows = session.execute(select(PriceRule).where(
            PriceRule.customer_id == customer.id,
            PriceRule.name == "RG AKE")
            .order_by(PriceRule.version)).scalars().all()
        assert [(r.version, r.params["discount_pct"]) for r in rows] == [
            (1, 35), (2, 33)]

        # dropping a rule from the file only lists it ...
        dropped = plan(session, entries[:1])
        assert [e.name for e, _ in dropped["missing"]
                if e.customer_id == customer.id] == ["RG AKE"]
        # ... --retire-missing supersedes it with an inactive version
        own = {**dropped, "missing": [(e, n) for e, n in dropped["missing"]
                                      if e.customer_id == customer.id]}
        apply(session, own, retire_missing=True)
        session.commit()
        latest = session.execute(select(PriceRule).where(
            PriceRule.customer_id == customer.id,
            PriceRule.name == "RG AKE")
            .order_by(PriceRule.version.desc())).scalars().first()
        assert latest.version == 3 and latest.active is False
    finally:
        session.rollback()
        session.close()


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_loaded_rules_price_a_line_most_specific_wins():
    """The loader's output is exactly what the engine consumes: the
    seed's AKE Klappen get the Rabattgruppe condition, which REPLACES the
    Stammrabatt, with the transparency note on the line."""
    from app.models import CatalogProduct, PriceRule
    from app.pricing import price_line
    session = SessionLocal()
    try:
        customer = _customer(session)
        no = customer.erp_customer_no
        result = plan(session, [
            {"name": "Stamm", "customer": no, "type": "discount",
             "discount_pct": 12},
            {"name": "RG AKE", "customer": no, "type": "discount",
             "scope": "rabattgruppe", "rabattgruppe": "AKE",
             "discount_pct": 35}])
        assert not result["warnings"]          # AKE exists in the seed batch
        apply(session, result)
        session.commit()
        product = session.execute(select(CatalogProduct).where(
            CatalogProduct.article_no == "AK-100-16-14408")).scalars().first()
        rules = session.execute(select(PriceRule)).scalars().all()
        priced = price_line(product, 2, rules, customer_id=customer.id,
                            discount_alert_pct=99.0)
        assert priced.discount_pct == Decimal("35.00")
        assert priced.applied_rules["rules"][0]["note"] == (
            "Rabattgruppe AKE: 35 % ersetzt Stamm 12 %")
    finally:
        session.rollback()
        session.close()


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_future_dated_change_keeps_the_current_version_in_force():
    """Review find: a changed rule with a future valid_from became v2,
    the engine picked v2 as 'current', skipped it as not yet valid — and
    v1 was gone: list price, default floor, no alert, no plan warning."""
    from datetime import timedelta

    from app.models import CatalogProduct, PriceRule
    from app.pricing import price_line
    session = SessionLocal()
    try:
        customer = _customer(session)
        no = customer.erp_customer_no
        entries = [
            {"name": "Stamm", "customer": no, "type": "discount",
             "discount_pct": 12},
            {"name": "Marge", "customer": no, "type": "floor_margin",
             "floor_pct": 24}]
        apply(session, plan(session, entries))
        session.commit()
        start = date.today() + timedelta(days=40)
        entries[0].update(discount_pct=15, valid_from=start.isoformat())
        entries[1].update(floor_pct=30, valid_from=start.isoformat())
        changed = plan(session, entries)
        assert len(changed["changed"]) == 2
        shown = start.strftime("%d.%m.%Y")
        assert (f"Regel 'Stamm': v2 gilt erst ab {shown} — bis dahin gilt "
                f"weiter v1: 12 %") in changed["warnings"]
        assert (f"Regel 'Marge': v2 gilt erst ab {shown} — bis dahin gilt "
                f"weiter v1: Mindestmarge 24 %") in changed["warnings"]
        apply(session, changed)
        session.commit()

        product = session.execute(select(CatalogProduct).where(
            CatalogProduct.article_no == "AK-100-16-14408")).scalars().first()
        rules = session.execute(select(PriceRule)).scalars().all()
        today = price_line(product, 4, rules, customer_id=customer.id,
                           discount_alert_pct=99.0)
        assert today.discount_pct == Decimal("12.00")
        assert (today.margin_floor_pct, today.floor_source) == (24.0, "Marge")
        later = price_line(product, 4, rules, customer_id=customer.id,
                           discount_alert_pct=99.0,
                           at=datetime.combine(start + timedelta(days=1),
                                               datetime.min.time(),
                                               tzinfo=timezone.utc))
        assert later.discount_pct == Decimal("15.00")
        assert later.margin_floor_pct == 30.0

        # --retire-missing retires NOW, even when the newest version is
        # the future-dated one (copying its valid_from kept v1 running)
        dropped = plan(session, entries[1:])
        own = {**dropped, "missing": [(e, n) for e, n in dropped["missing"]
                                      if e.customer_id == customer.id]}
        assert [e.name for e, _ in own["missing"]] == ["Stamm"]
        apply(session, own, retire_missing=True)
        session.commit()
        rules = session.execute(select(PriceRule)).scalars().all()
        assert price_line(product, 4, rules, customer_id=customer.id,
                          discount_alert_pct=99.0).discount_pct == 0
    finally:
        session.rollback()
        session.close()


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_unknown_scope_key_warns_and_invalid_file_writes_nothing():
    from app.models import PriceRule
    session = SessionLocal()
    try:
        customer = _customer(session)
        no = customer.erp_customer_no
        result = plan(session, [{"name": "RG X", "customer": no,
                                 "type": "discount", "scope": "rabattgruppe",
                                 "rabattgruppe": "GIBTSNICHT",
                                 "discount_pct": 5}])
        assert any("GIBTSNICHT" in w for w in result["warnings"])
        before = session.execute(select(PriceRule)).scalars().all()
        with pytest.raises(RuleFileError):
            plan(session, [{"name": "ok", "customer": no, "type": "discount",
                            "discount_pct": 5},
                           {"name": "kaputt", "type": "discount"}])
        assert len(session.execute(select(PriceRule)).scalars().all()) \
            == len(before)
    finally:
        session.rollback()
        session.close()


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_example_file_dry_run_against_the_seed(capsys):
    from scripts.import_price_rules import run
    result = run(ROOT / "config" / "price_rules.example.yaml", dry_run=True)
    out = capsys.readouterr().out
    assert "Probelauf: nichts geschrieben" in out
    assert "Rabattgruppe AKE Bauhaus" in out
    assert "inserted" not in result
