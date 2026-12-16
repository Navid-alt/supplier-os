"""Pricing arithmetic pinned: multiplicative stacking in ratified order,
quantity-break thresholds, floor-margin flags without re-pricing, discount
anomaly, full applied_rules transparency. Pure unit tests."""

from decimal import Decimal
from types import SimpleNamespace

from app.pricing import price_line


def product(list_price="100.00", cost="62.00", article_no="AK-100-16",
            rabattgruppe="12", family="absperrklappe"):
    return SimpleNamespace(list_price=Decimal(list_price),
                           cost_price=Decimal(cost) if cost else None,
                           article_no=article_no, rabattgruppe=rabattgruppe,
                           product_family=family)


def rule(rule_type, pct, name=None, customer_id=None, min_qty=None,
         active=True, **scope):
    params = {"discount_pct": pct, **scope}
    if min_qty is not None:
        params["min_qty"] = min_qty
    return SimpleNamespace(rule_type=rule_type, params=params,
                           customer_id=customer_id, active=active,
                           name=name or f"{rule_type} {pct}%")


def test_single_customer_discount():
    priced = price_line(product(), 5, [rule("customer_discount", 12)])
    assert priced.discount_pct == Decimal("12.00")
    assert priced.line_total == Decimal("440.00")  # 100*0.88*5
    assert priced.applied_rules["rules"][0]["pct"] == 12


def test_discounts_stack_multiplicatively_in_order():
    rules = [rule("quantity_break", 5, min_qty=10),
             rule("customer_discount", 12)]
    priced = price_line(product(), 10, rules)
    # 0.88 * 0.95 = 0.836 -> 16.4% combined, NOT 17%
    assert priced.discount_pct == Decimal("16.40")
    assert priced.line_total == Decimal("836.00")
    types = [r["type"] for r in priced.applied_rules["rules"]]
    assert types == ["customer_discount", "quantity_break"]  # ratified order


def test_quantity_break_respects_threshold():
    rules = [rule("quantity_break", 5, min_qty=10)]
    below = price_line(product(), 9, rules)
    at = price_line(product(), 10, rules)
    assert below.discount_pct == 0 and at.discount_pct == Decimal("5.00")


def test_foreign_customer_rule_does_not_apply():
    priced = price_line(product(), 1,
                        [rule("customer_discount", 12, customer_id="other")],
                        customer_id="mine")
    assert priced.discount_pct == 0


def test_margin_floor_flags_but_never_reprices():
    # cost 62, price after 30% discount = 70 -> margin 11.4% < 15%
    priced = price_line(product(), 1, [rule("customer_discount", 30)],
                        margin_floor_pct=15.0, discount_alert_pct=99.0)
    kinds = [a["kind"] for a in priced.alerts]
    assert kinds == ["margin_floor"]
    assert priced.line_total == Decimal("70.00")  # price untouched


def test_discount_anomaly_alert():
    priced = price_line(product("100.00", None), 1,
                        [rule("customer_discount", 25)],
                        discount_alert_pct=20.0)
    assert [a["kind"] for a in priced.alerts] == ["discount_anomaly"]


def test_no_cost_price_means_no_margin_alert():
    priced = price_line(product("100.00", None), 1,
                        [rule("customer_discount", 30)],
                        margin_floor_pct=15.0, discount_alert_pct=99.0)
    assert priced.alerts == []


def versioned(rule_type, pct, name, version, **kw):
    r = rule(rule_type, pct, name=name, **kw)
    r.version = version
    return r


def test_supersede_by_insert_replaces_not_stacks():
    """Hard rule: price rules are superseded by INSERT, never mutated. Both
    versions used to apply — a 12% rule re-issued as 15% charged 25.2%."""
    rules = [versioned("customer_discount", 12, "Stammrabatt", 1),
             versioned("customer_discount", 15, "Stammrabatt", 2)]
    priced = price_line(product(), 10, rules)
    assert priced.discount_pct == Decimal("15.00")
    assert priced.line_total == Decimal("850.00")
    assert [r["pct"] for r in priced.applied_rules["rules"]] == [15]


def test_validity_window_is_honoured():
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    expired = rule("customer_discount", 12, name="Aktion")
    expired.valid_to = now - timedelta(days=1)
    assert price_line(product(), 10, [expired]).discount_pct == 0

    future = rule("customer_discount", 12, name="Aktion")
    future.valid_from = now + timedelta(days=1)
    assert price_line(product(), 10, [future]).discount_pct == 0

    live = rule("customer_discount", 12, name="Aktion")
    live.valid_from, live.valid_to = (now - timedelta(days=1),
                                      now + timedelta(days=1))
    assert price_line(product(), 10, [live]).discount_pct == Decimal("12.00")


def test_only_the_best_quantity_tier_applies():
    """A staffel is a table, not a stack: 60 pieces against (>=10: 5%,
    >=50: 10%) owes 10%, not 1-(0.95*0.90)=14.5%."""
    tiers = [rule("quantity_break", 5, name="t1", min_qty=10),
             rule("quantity_break", 10, name="t2", min_qty=50)]
    priced = price_line(product(), 60, tiers)
    assert priced.discount_pct == Decimal("10.00")
    assert priced.line_total == Decimal("5400.00")
    assert len(priced.applied_rules["rules"]) == 1
    # below the top tier the lower one still applies
    assert price_line(product(), 20, tiers).discount_pct == Decimal("5.00")


def test_unevaluated_rule_type_is_alerted_never_silent():
    priced = price_line(product(), 5, [rule("bonus_scheme", 10, name="Bonus")])
    assert [a["kind"] for a in priced.alerts] == ["rule_not_evaluated"]
    assert priced.discount_pct == 0


def test_malformed_scoped_rule_is_alerted_never_applied_to_all():
    """A family_discount without its family would, applied blindly, be a
    discount on EVERY article — it must be alerted, never guessed."""
    priced = price_line(product(), 5, [rule("family_discount", 10, name="Fam")])
    (alert,) = priced.alerts
    assert alert["kind"] == "rule_not_evaluated"
    assert "Geltungsbereich" in alert["note"]
    assert priced.discount_pct == 0
    confused = rule("customer_discount", 10, name="X", family="kugelhahn")
    assert [a["kind"] for a in price_line(product(), 5, [confused]).alerts]         == ["rule_not_evaluated"]


def test_rule_order_from_db_does_not_change_the_price():
    import random
    rules = [versioned("customer_discount", 12, "S", 1),
             versioned("customer_discount", 15, "S", 2),
             rule("quantity_break", 5, name="t1", min_qty=10),
             rule("quantity_break", 10, name="t2", min_qty=50)]
    seen = set()
    for _ in range(25):
        random.shuffle(rules)
        priced = price_line(product(), 60, list(rules))
        seen.add((str(priced.discount_pct), str(priced.applied_rules)))
    assert len(seen) == 1


# ---------------------------------------------- most specific wins (P1)

def test_rabattgruppe_discount_replaces_the_stammrabatt():
    """Precedence rule: a Rabattgruppe condition REPLACES the
    customer's general discount for its articles — 35 %, never
    1-(0.88*0.65) = 42.8 %."""
    rules = [rule("customer_discount", 12, name="Stammrabatt", customer_id="c"),
             rule("rabattgruppe_discount", 35, name="RG 12", customer_id="c",
                  rabattgruppe="12")]
    priced = price_line(product(), 5, rules, customer_id="c")
    assert priced.discount_pct == Decimal("35.00")
    assert priced.line_total == Decimal("325.00")
    (applied,) = priced.applied_rules["rules"]
    assert applied["note"] == "Rabattgruppe 12: 35 % ersetzt Stammrabatt 12 %"
    assert [r["rule"] for r in priced.applied_rules["replaced"]] == [
        "Stammrabatt"]
    # an article OUTSIDE the group keeps the Stammrabatt
    other = price_line(product(rabattgruppe="40"), 5, rules, customer_id="c")
    assert other.discount_pct == Decimal("12.00")
    assert "replaced" not in other.applied_rules


def test_specificity_ladder_article_rg_family_all():
    rules = [rule("customer_discount", 10, name="Alle", customer_id="c"),
             rule("family_discount", 15, name="Klappen", customer_id="c",
                  family="absperrklappe"),
             rule("rabattgruppe_discount", 20, name="RG", customer_id="c",
                  rabattgruppe="12"),
             rule("article_discount", 25, name="Art", customer_id="c",
                  article_no="AK-100-16")]
    assert price_line(product(), 1, rules, customer_id="c"
                      ).discount_pct == Decimal("25.00")
    assert price_line(product(article_no="AK-80-16"), 1, rules,
                      customer_id="c").discount_pct == Decimal("20.00")
    assert price_line(product(article_no="AK-80-16", rabattgruppe=None), 1,
                      rules, customer_id="c").discount_pct == Decimal("15.00")
    assert price_line(product(article_no="KH-25", rabattgruppe=None,
                              family="kugelhahn"), 1, rules,
                      customer_id="c").discount_pct == Decimal("10.00")


def test_customer_specific_beats_generic_on_the_same_scope():
    rules = [rule("rabattgruppe_discount", 30, name="RG Liste",
                  rabattgruppe="12"),
             rule("rabattgruppe_discount", 35, name="RG Kunde",
                  customer_id="c", rabattgruppe="12")]
    priced = price_line(product(), 1, rules, customer_id="c")
    assert priced.discount_pct == Decimal("35.00")
    # another customer only has the generic list condition
    assert price_line(product(), 1, rules, customer_id="d"
                      ).discount_pct == Decimal("30.00")


def test_generic_scoped_rule_replacing_a_negotiated_one_is_flagged():
    """Scope decides first, so a list-wide family Aktion replaces THIS
    customer's Stammrabatt — deterministic, but flagged for a human."""
    rules = [rule("customer_discount", 12, name="Stammrabatt", customer_id="c"),
             rule("family_discount", 8, name="Herbstaktion",
                  family="absperrklappe")]
    priced = price_line(product(), 1, rules, customer_id="c",
                        discount_alert_pct=99.0)
    assert priced.discount_pct == Decimal("8.00")
    (alert,) = [a for a in priced.alerts if a["kind"] == "rule_precedence"]
    assert alert["note"] == ("Rabatt: allgemeine Regel 'Herbstaktion' "
                             "ersetzt die Kundenkondition Stammrabatt — "
                             "bitte prüfen")
    # the customer's OWN scoped condition replacing its Stammrabatt is the
    # ratified case: no flag
    own = [rules[0], rule("family_discount", 20, name="Klappen",
                          customer_id="c", family="absperrklappe")]
    assert not [a for a in price_line(product(), 1, own, customer_id="c",
                                      discount_alert_pct=99.0).alerts
                if a["kind"] == "rule_precedence"]


def test_scope_keys_compare_trimmed_and_case_insensitive():
    rules = [rule("rabattgruppe_discount", 20, name="RG", rabattgruppe=" ab1 ")]
    assert price_line(product(rabattgruppe="AB1"), 1, rules
                      ).discount_pct == Decimal("20.00")
    # a product WITHOUT a group never matches a group rule
    assert price_line(product(rabattgruppe=None), 1, rules).discount_pct == 0


def test_quantity_break_still_stacks_after_the_winning_discount():
    rules = [rule("customer_discount", 12, name="Stamm"),
             rule("rabattgruppe_discount", 35, name="RG", rabattgruppe="12"),
             rule("quantity_break", 5, name="Staffel", min_qty=10)]
    priced = price_line(product(), 10, rules)
    # 0.65 * 0.95 = 0.6175 -> 38.25 %; the Stammrabatt plays no part
    assert priced.discount_pct == Decimal("38.25")
    assert [r["type"] for r in priced.applied_rules["rules"]] == [
        "rabattgruppe_discount", "quantity_break"]


def test_scoped_staffel_table_replaces_the_general_table():
    general = SimpleNamespace(
        rule_type="quantity_break", name="Staffel allgemein",
        customer_id=None, active=True,
        params={"tiers": [{"min_qty": 10, "discount_pct": 3}]})
    klappen = SimpleNamespace(
        rule_type="quantity_break", name="Staffel Klappen",
        customer_id=None, active=True,
        params={"family": "absperrklappe",
                "tiers": [{"min_qty": 50, "discount_pct": 5},
                          {"min_qty": 100, "discount_pct": 8}]})
    # 20 Klappen: the Klappen table governs and has no tier at 20
    assert price_line(product(), 20, [general, klappen]).discount_pct == 0
    big = price_line(product(), 120, [general, klappen])
    assert big.discount_pct == Decimal("8.00")
    assert big.applied_rules["rules"][0]["note"] == (
        "Staffel Klappen ab 100: 8 % ersetzt Staffel allgemein")
    # a Kugelhahn is not covered by the Klappen table
    assert price_line(product(family="kugelhahn", rabattgruppe=None), 20,
                      [general, klappen]).discount_pct == Decimal("3.00")


def test_malformed_staffel_is_alerted():
    broken = SimpleNamespace(rule_type="quantity_break", name="Kaputt",
                             customer_id=None, active=True,
                             params={"tiers": [{"discount_pct": 5}]})
    priced = price_line(product(), 20, [broken])
    assert [a["kind"] for a in priced.alerts] == ["rule_not_evaluated"]
    assert priced.discount_pct == 0


def test_superseded_scoped_rule_uses_the_new_version_only():
    v1 = rule("rabattgruppe_discount", 30, name="RG", rabattgruppe="12")
    v1.version = 1
    v2 = rule("rabattgruppe_discount", 33, name="RG", rabattgruppe="12")
    v2.version = 2
    assert price_line(product(), 1, [v2, v1]).discount_pct == Decimal("33.00")
    retired = rule("rabattgruppe_discount", 33, name="RG", rabattgruppe="12",
                   active=False)
    retired.version = 3
    assert price_line(product(), 1, [v1, v2, retired]).discount_pct == 0


# ------------------------------------------------- floor_margin rules (P2)

def floor(pct, name, customer_id=None, **scope):
    return SimpleNamespace(rule_type="floor_margin", name=name,
                           customer_id=customer_id, active=True,
                           params={"floor_pct": pct, **scope})


def test_floor_margin_rule_overrides_the_default_floor():
    # cost 62, 25 % discount -> 75 -> margin 17.3 %: fine at the 15 %
    # default, below a 20 % floor for this customer
    rules = [rule("customer_discount", 25, name="S", customer_id="c"),
             floor(20, "Mindestmarge Kunde", customer_id="c")]
    priced = price_line(product(), 1, rules, customer_id="c",
                        margin_floor_pct=15.0, discount_alert_pct=99.0)
    (alert,) = priced.alerts
    assert alert["kind"] == "margin_floor"
    assert alert["floor_pct"] == 20.0
    assert alert["floor_source"] == "Mindestmarge Kunde"
    assert priced.line_total == Decimal("75.00")      # guard only
    assert priced.applied_rules["margin_floor"] == {
        "pct": 20.0, "source": "Mindestmarge Kunde"}
    other = price_line(product(), 1, rules[:1], customer_id="c",
                       margin_floor_pct=15.0, discount_alert_pct=99.0)
    assert other.alerts == []


def test_family_floor_is_more_specific_than_customer_floor():
    rules = [floor(10, "Kunde niedrig", customer_id="c"),
             floor(25, "Klappen", family="absperrklappe")]
    priced = price_line(product(), 1, rules, customer_id="c",
                        margin_floor_pct=15.0, discount_alert_pct=99.0)
    # list 100, cost 62 -> margin 38 %: above both; check the resolution
    assert priced.applied_rules["margin_floor"]["source"] == "Klappen"
    lower = price_line(product(cost="80.00"), 1, rules, customer_id="c",
                       margin_floor_pct=15.0, discount_alert_pct=99.0)
    assert [a["floor_pct"] for a in lower.alerts] == [25.0]


def test_two_floors_on_one_tier_the_higher_guards():
    from app.pricing import resolve_margin_floor
    rules = [floor(18, "A", family="absperrklappe"),
             floor(22, "B", family="absperrklappe")]
    assert resolve_margin_floor(rules, product(), None, 15.0) == (22.0, "B")
    assert resolve_margin_floor([], product(), None, 15.0) == (15.0,
                                                               "Standard")


def test_floor_rule_never_reprices_even_far_below():
    rules = [rule("customer_discount", 50, name="S"), floor(30, "Hoch")]
    priced = price_line(product(), 2, rules, discount_alert_pct=99.0)
    assert priced.line_total == Decimal("100.00")
    assert [a["kind"] for a in priced.alerts] == ["margin_floor"]


def test_explicit_cost_source_is_named_in_the_alert():
    from app.pricing import Cost
    priced = price_line(product(cost=None), 1,
                        [rule("customer_discount", 30, name="S")],
                        discount_alert_pct=99.0,
                        cost=Cost(Decimal("65.00"), "EK-Liste ek.csv"))
    (alert,) = priced.alerts
    assert alert["cost_source"] == "EK-Liste ek.csv"
    assert priced.applied_rules["cost"] == {"price": 65.0,
                                            "source": "EK-Liste ek.csv"}


# ---------------------------------------------- discount history (P3)

def hist(pct, days_ago, article_no="AK-100-16", rabattgruppe="12",
         family="absperrklappe"):
    from datetime import datetime, timedelta, timezone

    from app.pricing import HistoryEntry
    return HistoryEntry(article_no=article_no, rabattgruppe=rabattgruppe,
                        family=family, pct=Decimal(str(pct)),
                        sent_at=datetime(2026, 9, 1, tzinfo=timezone.utc)
                        - timedelta(days=days_ago), ref=str(days_ago))


def test_history_alert_brief_demo_line():
    from app.pricing import discount_history_alert
    history = [hist(8, 10), hist(8, 20), hist(8, 30), hist(20, 40)]
    alert = discount_history_alert(history, product(), Decimal("12"),
                                   threshold_pp=3.0, window=3)
    assert alert["kind"] == "discount_history"
    assert alert["note"] == ("Kunde erhielt zuletzt 3× 8 % (dieser Artikel)"
                             " — aktuell 12 %")
    assert alert["reference_pct"] == 8.0 and alert["basis"] == "article"


def test_history_within_threshold_is_silent():
    from app.pricing import discount_history_alert
    history = [hist(10, 1), hist(11, 2), hist(10, 3)]
    assert discount_history_alert(history, product(), Decimal("12"),
                                  threshold_pp=3.0) is None


def test_history_falls_back_rabattgruppe_family_customer():
    from app.pricing import discount_history_alert
    other_article = [hist(5, 1, article_no="X"), hist(5, 2, article_no="Y")]
    alert = discount_history_alert(other_article, product(), Decimal("20"))
    assert alert["basis"] == "rabattgruppe"
    assert "Rabattgruppe 12" in alert["note"]
    fam = [hist(5, 1, article_no="X", rabattgruppe="99")]
    assert discount_history_alert(fam, product(), Decimal("20")
                                  )["basis"] == "family"
    anything = [hist(5, 1, article_no="X", rabattgruppe="99",
                     family="kugelhahn")]
    assert discount_history_alert(anything, product(), Decimal("20")
                                  )["basis"] == "customer"
    assert discount_history_alert([], product(), Decimal("20")) is None


def test_history_mixed_values_name_the_median_and_lower_is_flagged_too():
    from app.pricing import discount_history_alert
    history = [hist("12.5", 1), hist(15, 2), hist(14, 3)]
    alert = discount_history_alert(history, product(), Decimal("5"))
    assert alert["reference_pct"] == 14.0
    assert alert["note"] == ("Kunde erhielt zuletzt 12,5 % · 15 % · 14 % "
                             "(dieser Artikel, Median 14 %) — aktuell 5 %")


def test_history_uses_newest_entries_deterministically():
    import random

    from app.pricing import discount_history_alert
    history = ([hist(8, d) for d in (1, 2, 3)]
               + [hist(30, d) for d in (4, 5, 6)])
    seen = set()
    for _ in range(10):
        random.shuffle(history)
        seen.add(discount_history_alert(history, product(), Decimal("12"),
                                        window=3)["note"])
    assert seen == {"Kunde erhielt zuletzt 3× 8 % (dieser Artikel) — "
                    "aktuell 12 %"}


def test_effective_discount_counts_unit_price_overrides():
    from app.pricing import effective_discount_pct
    assert effective_discount_pct(Decimal("100"), Decimal("100"),
                                  Decimal("12")) == Decimal("12.00")
    # negotiated unit price 90 at 12 % -> 79.20 net = 20.8 % off list
    assert effective_discount_pct(Decimal("100"), Decimal("90"),
                                  Decimal("12")) == Decimal("20.80")


# ---------------------------------- versions vs validity windows (review)

def _version(base, version, valid_from=None, valid_to=None, active=True):
    base.version = version
    base.valid_from = valid_from
    base.valid_to = valid_to
    base.active = active
    return base


def test_future_dated_new_version_leaves_the_current_one_in_force():
    """v2 (15 % from 01.11.) used to win the version pick, then fail the
    window check — v1's 12 % was already dropped: list price, no alert."""
    from datetime import datetime, timezone
    nov = datetime(2026, 11, 1, tzinfo=timezone.utc)
    today = datetime(2026, 9, 27, tzinfo=timezone.utc)
    v1 = _version(rule("customer_discount", 12, name="Stamm",
                       customer_id="c"), 1)
    v2 = _version(rule("customer_discount", 15, name="Stamm",
                       customer_id="c"), 2, valid_from=nov)
    before = price_line(product(), 10, [v2, v1], customer_id="c", at=today)
    assert before.discount_pct == Decimal("12.00")
    assert before.line_total == Decimal("880.00")
    assert before.applied_rules["rules"][0]["version"] == 1
    after = price_line(product(), 10, [v1, v2], customer_id="c",
                       at=datetime(2026, 11, 2, tzinfo=timezone.utc))
    assert after.discount_pct == Decimal("15.00")
    assert after.applied_rules["rules"][0]["version"] == 2


def test_future_dated_floor_change_keeps_the_current_customer_floor():
    from datetime import datetime, timezone

    from app.pricing import resolve_margin_floor
    today = datetime(2026, 9, 27, tzinfo=timezone.utc)
    nov = datetime(2026, 11, 1, tzinfo=timezone.utc)
    f1 = _version(SimpleNamespace(rule_type="floor_margin", name="Marge B",
                                  customer_id="c", params={"floor_pct": 24}),
                  1)
    f2 = _version(SimpleNamespace(rule_type="floor_margin", name="Marge B",
                                  customer_id="c", params={"floor_pct": 30}),
                  2, valid_from=nov)
    assert resolve_margin_floor([f1, f2], product(), "c", 15.0,
                                at=today) == (24.0, "Marge B")
    # cost 80 on a 100 list price = 20 % margin: below the 24 % floor
    priced = price_line(product(cost="80.00"), 1, [f1, f2], customer_id="c",
                        at=today)
    assert [a["floor_pct"] for a in priced.alerts
            if a["kind"] == "margin_floor"] == [24.0]


def test_begun_newest_version_retires_for_good():
    from datetime import datetime, timezone
    today = datetime(2026, 9, 27, tzinfo=timezone.utc)
    v1 = _version(rule("customer_discount", 12, name="Stamm"), 1)
    # retired now: nothing applies, v1 does not come back
    retired = _version(rule("customer_discount", 12, name="Stamm"), 2,
                       active=False)
    assert price_line(product(), 1, [v1, retired], at=today
                      ).discount_pct == 0
    # retired from November: v1 still applies until then
    later = _version(rule("customer_discount", 12, name="Stamm"), 2,
                     active=False,
                     valid_from=datetime(2026, 11, 1, tzinfo=timezone.utc))
    assert price_line(product(), 1, [v1, later], at=today
                      ).discount_pct == Decimal("12.00")
    assert price_line(product(), 1, [v1, later],
                      at=datetime(2026, 11, 2, tzinfo=timezone.utc)
                      ).discount_pct == 0
    # an expired newest version does not revive its predecessor either
    expired = _version(rule("customer_discount", 15, name="Stamm"), 2,
                       valid_to=datetime(2026, 9, 1, tzinfo=timezone.utc))
    assert price_line(product(), 1, [v1, expired], at=today
                      ).discount_pct == 0


# ------------------------------ negotiated Staffel replaced (review find)

def _table(name, customer_id=None, **params):
    return SimpleNamespace(rule_type="quantity_break", name=name,
                           customer_id=customer_id, active=True,
                           params=params)


def test_negotiated_staffel_replaced_without_an_applying_tier_is_flagged():
    """20 Klappen: the generic family table governs but has no tier at
    20 — the customer lost the whole negotiated Staffel, silently."""
    rules = [_table("Staffel Kunde", customer_id="c",
                    tiers=[{"min_qty": 10, "discount_pct": 5}]),
             _table("Staffel Klappen", family="absperrklappe",
                    tiers=[{"min_qty": 50, "discount_pct": 3}])]
    priced = price_line(product(), 20, rules, customer_id="c")
    assert priced.discount_pct == 0         # the ratified replacement...
    (alert,) = [a for a in priced.alerts if a["kind"] == "rule_precedence"]
    assert alert["rule"] == "Staffel Klappen"       # ...flagged
    assert alert["replaced"] == ["Staffel Kunde"]
    assert alert["note"] == (
        "Staffel: allgemeine Regel 'Staffel Klappen' ersetzt die "
        "Kundenkondition Staffel Kunde (bei dieser Menge greift keine "
        "Stufe; Kundenstaffel hätte ab 10: 5 % ergeben) — bitte prüfen")
    # a tier applying keeps the flag, naming what was given up
    (big,) = [a for a in price_line(product(), 60, rules, customer_id="c"
                                    ).alerts
              if a["kind"] == "rule_precedence"]
    assert big["note"] == (
        "Staffel: allgemeine Regel 'Staffel Klappen' ersetzt die "
        "Kundenkondition Staffel Kunde (Kundenstaffel hätte ab 10: 5 % "
        "ergeben) — bitte prüfen")
    # the customer's OWN family table replacing its general one: no flag
    own = [rules[0], _table("Klappen Kunde", customer_id="c",
                            family="absperrklappe",
                            tiers=[{"min_qty": 50, "discount_pct": 3}])]
    assert not [a for a in price_line(product(), 20, own, customer_id="c"
                                      ).alerts
                if a["kind"] == "rule_precedence"]


# ------------------------------------ stored figures produce the total

def test_line_total_follows_the_stored_discount():
    """10 % + 5 % (same tier) + Staffel 3 % = 17.065 %: the total was
    computed from the unrounded stack (829,35 x 50 = 41.467,50) next to a
    stored 17,06 %, so list x (1 - Rabatt) x Menge (mail, PDF, ERP export)
    disagreed with the Gesamt. Now the stored figure (rounded half up,
    as the Numeric column does) is the one the total comes from."""
    from app.pricing import net_unit_price
    rules = [rule("customer_discount", 10, name="A"),
             rule("customer_discount", 5, name="B"),
             rule("quantity_break", 3, name="Staffel", min_qty=10)]
    priced = price_line(product(list_price="1000.00", cost=None), 50, rules)
    assert priced.discount_pct == Decimal("17.07")
    net = net_unit_price(priced.unit_price, priced.discount_pct)
    assert net == Decimal("829.30")
    assert priced.line_total == net * 50 == Decimal("41465.00")
    for pcts, qty in (((Decimal("12.5"),), 10), ((Decimal("7.5"),), 10),
                      ((Decimal("12.5"), Decimal("7.5")), 7)):
        stack = [rule("customer_discount", p, name=f"R{i}")
                 for i, p in enumerate(pcts)]
        stack.append(rule("quantity_break", Decimal("2.5"), name="S",
                          min_qty=1))
        line = price_line(product(list_price="999.99", cost=None), qty,
                          stack)
        assert line.line_total == (net_unit_price(
            line.unit_price, line.discount_pct) * qty)
