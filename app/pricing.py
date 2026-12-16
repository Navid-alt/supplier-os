"""Pricing engine — deterministic, transparent, guarded.

Discount precedence (MOST SPECIFIC WINS).
A discount rule's SCOPE says which articles it covers: article
(article_discount) > Rabattgruppe (rabattgruppe_discount) > product
family (family_discount) > all articles (customer_discount); within one
scope a customer-specific rule beats a customer-less one. For an article
only the most specific tier with a live rule applies — a 35 % Rabatt-
gruppe condition REPLACES the 12 % Stammrabatt, it never stacks on top
of it. Several rules on the SAME tier stack multiplicatively, as before.
Scope outranks customer-specificity, so a customer-less scoped rule (a
list-wide Aktion) can replace a discount negotiated with this customer —
that case is FLAGGED (rule_precedence), never silently arbitrated.

quantity_break stacks AFTER the discount, multiplicatively (ratified
2026-07-22). A Staffel is a table: one tier applies, never every tier
cleared; a table can be scoped like a discount (params article_no /
rabattgruppe / family) and the most specific table replaces the general
one for the articles it covers.

floor_margin is a GUARD: the most specific floor rule (else the
configured default) flags a line below the minimum margin; it never
silently re-prices — a human sees the alert in review and decides.
Every applied rule, every replaced rule and every alert lands in the
line's applied_rules JSONB — the reviewer always sees the arithmetic.
"""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from statistics import median
from typing import Any

CENT = Decimal("0.01")

# discount rule type -> the scope it covers
DISCOUNT_SCOPES = {
    "article_discount": "article",
    "rabattgruppe_discount": "rabattgruppe",
    "family_discount": "family",
    "customer_discount": "all",
}
# Rule types the engine evaluates. An active rule of any OTHER type (or
# a malformed one) is ALERTED, never silently dropped — a configured
# discount that vanishes without a trace is exactly the silent-money-bug
# this system forbids.
EVALUATED_TYPES = ("customer_discount", "family_discount",
                   "rabattgruppe_discount", "article_discount",
                   "quantity_break", "floor_margin")
SCOPE_KEYS = {"article": "article_no", "rabattgruppe": "rabattgruppe",
              "family": "family"}
SCOPE_RANK = {"all": 0, "family": 1, "rabattgruppe": 2, "article": 3}


@dataclass(frozen=True)
class PricedLine:
    unit_price: Decimal          # list price (per piece, undiscounted)
    discount_pct: Decimal        # combined effective discount
    line_total: Decimal
    applied_rules: dict
    alerts: list = field(default_factory=list)
    margin_floor_pct: float = 15.0
    floor_source: str = "Standard"


@dataclass(frozen=True)
class Cost:
    """The Einkaufspreis the margin guard judges against, with where it
    came from — the alert names its source so a stale EK is visible."""
    price: Decimal
    source: str


class _Malformed(Exception):
    pass


def _aware(value):
    """valid_from/valid_to are DateTime(timezone=True), but a hand-built
    rule may carry a naive one; compare in UTC rather than raising."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _version_key(rule):
    # id breaks version ties deterministically: two runs must agree.
    return (getattr(rule, "version", 1) or 1, str(getattr(rule, "id", "")))


def _begun(rule, at) -> bool:
    valid_from = _aware(getattr(rule, "valid_from", None))
    return valid_from is None or at >= valid_from


def _current_versions(rules, at=None):
    """Supersede-by-INSERT (hard rule): re-issuing a rule as a
    new version REPLACES its predecessor. Without this, inserting v2 of a
    12% Stammrabatt as 15% charged 1-(0.88*0.85) = 25.2% — both versions
    stacked. Identity = (rule_type, name, customer_id); highest version wins.

    at=None: the newest DECLARED version (what the loader diffs against).
    With `at`: the version IN FORCE then — the highest one that has
    already begun (valid_from <= at). A change dated into the future
    (v2 15 % from 01.11.) leaves v1 in force until that day; choosing v2
    first and only then skipping it as not-yet-valid dropped v1 too and
    priced at list, without any alert. A version that has begun retires
    every lower one for good: an expired or inactive newest version never
    brings its predecessor back.
    """
    latest: dict[tuple[Any, ...], Any] = {}
    for rule in rules:
        if at is not None and not _begun(rule, at):
            continue
        key = (rule.rule_type, rule.name, getattr(rule, "customer_id", None))
        current = latest.get(key)
        if current is None or _version_key(rule) > _version_key(current):
            latest[key] = rule
    # sorted: the DB hands rules over unordered, and identical inputs must
    # produce identical applied_rules.
    return sorted(latest.values(),
                  key=lambda r: (r.rule_type, str(r.name),
                                 str(getattr(r, "customer_id", None)),
                                 _version_key(r)))


def _key(value) -> str:
    return str(value).strip().casefold() if value is not None else ""


def _number(params, key, upper=None) -> Decimal:
    raw = (params or {}).get(key)
    try:
        value = Decimal(str(raw)) if raw is not None else None
    except (InvalidOperation, ValueError):
        value = None
    if value is None or not value.is_finite():
        raise _Malformed(f"Parameter '{key}' fehlt oder ist keine Zahl")
    if value < 0 or (upper is not None and value >= upper):
        raise _Malformed(f"Parameter '{key}' = {raw} außerhalb des "
                         f"zulässigen Bereichs")
    return value


def _pct(params, key) -> Decimal:
    # 100 % is excluded: a free article is a deal a human types in as an
    # override, never a rule outcome
    return _number(params, key, upper=Decimal(100))


def _scope(rule) -> tuple[str, str | None]:
    """(scope, value) of a rule; raises _Malformed when the parameters
    do not say unambiguously which articles it covers."""
    params = rule.params or {}
    present = [scope for scope, key in SCOPE_KEYS.items()
               if _key(params.get(key))]
    if rule.rule_type in DISCOUNT_SCOPES:
        scope = DISCOUNT_SCOPES[rule.rule_type]
        if scope == "all":
            if present:
                # a customer_discount carrying a family key is a confused
                # rule: applying it to ALL articles would over-discount
                raise _Malformed(
                    f"customer_discount gilt für alle Artikel — Parameter "
                    f"'{SCOPE_KEYS[present[0]]}' gehört zu einem anderen "
                    f"Regeltyp")
            return "all", None
        value = params.get(SCOPE_KEYS[scope])
        if not _key(value) or present != [scope]:
            raise _Malformed(f"Geltungsbereich '{SCOPE_KEYS[scope]}' fehlt "
                             f"oder ist nicht eindeutig")
        return scope, str(value).strip()
    if len(present) > 1:
        raise _Malformed("mehrere Geltungsbereiche angegeben — nicht "
                         "eindeutig")
    if not present:
        return "all", None
    return present[0], str(params[SCOPE_KEYS[present[0]]]).strip()


def _covers(scope, value, product) -> bool:
    if scope == "all":
        return True
    attr = {"article": "article_no", "rabattgruppe": "rabattgruppe",
            "family": "product_family"}[scope]
    own = _key(getattr(product, attr, None))
    return bool(own) and own == _key(value)


def _tiers(rule) -> list:
    """[(min_qty, pct)] of a quantity_break rule: either one tier
    (min_qty + discount_pct, the original shape) or a 'tiers' table."""
    params = rule.params or {}
    raw = params.get("tiers")
    if raw is None:
        raw = [{"min_qty": params.get("min_qty"),
                "discount_pct": params.get("discount_pct")}]
    if not isinstance(raw, list) or not raw:
        raise _Malformed("Staffel ohne Stufen")
    tiers = []
    for tier in raw:
        if not isinstance(tier, dict):
            raise _Malformed("Staffelstufe ist kein Objekt")
        tiers.append((_number(tier, "min_qty"), _pct(tier, "discount_pct")))
    return tiers


def _specificity(rule, scope) -> tuple:
    return (SCOPE_RANK[scope],
            1 if getattr(rule, "customer_id", None) is not None else 0)


def net_unit_price(unit_price, discount_pct) -> Decimal:
    """THE net unit price of a line: list (or overridden) unit price
    less the stored discount, to the cent. One formula for the engine,
    reviewer overrides, the quote mail and the ERP export — so list x
    (1 - Rabatt) x Menge always equals the Gesamt printed next to it."""
    unit = Decimal(str(unit_price))
    discount = Decimal(str(discount_pct or 0))
    return (unit * (1 - discount / 100)).quantize(CENT, ROUND_HALF_UP)


def to_cent(value) -> Decimal:
    """A money or percent figure at the column scale (Numeric(.., 2)):
    the value a reviewer typed is priced exactly as it is stored."""
    return Decimal(str(value)).quantize(CENT, ROUND_HALF_UP)


def fmt_pct(value) -> str:
    """German percent figure: 8 -> '8', 12.5 -> '12,5', 16.40 -> '16,4'."""
    text = format(Decimal(str(value)).quantize(CENT).normalize(), "f")
    return text.replace(".", ",")


def _staffel_label(name: str) -> str:
    # "Staffel Absperrklappen" stays as named, never "Staffel Staffel ..."
    return name if "staffel" in name.casefold() else f"Staffel {name}"


def _label(scope, value, rule) -> str:
    return {"all": rule.name, "article": f"Artikel {value}",
            "rabattgruppe": f"Rabattgruppe {value}",
            "family": f"Familie {value}"}[scope]


@dataclass
class _Resolved:
    discounts: list = field(default_factory=list)      # [(rule, scope, value, pct)]
    replaced: list = field(default_factory=list)       # same shape
    tier: tuple | None = None                          # (rule, scope, value, min_qty, pct)
    tables: list = field(default_factory=list)         # winning Staffel tables
    tables_replaced: list = field(default_factory=list)
    floors: list = field(default_factory=list)         # [(rule, scope, value, pct)]
    problems: list = field(default_factory=list)       # [(rule, reason)]


def _pick_tier(tables, quantity) -> tuple | None:
    """(rule, scope, value, min_qty, pct) of the one tier these tables
    give at this quantity, or None. ONE tier applies, not every tier
    cleared: a 60-piece order against a (>=10: 5%, >=50: 10%) staffel
    owes 10%, not 1-(0.95*0.90)=14.5%."""
    qualifying = [
        (min_qty, pct, rule, scope, value)
        for rule, scope, value, tiers in tables
        for min_qty, pct in tiers
        if quantity is not None and Decimal(str(quantity)) >= min_qty]
    if not qualifying:
        return None
    min_qty, pct, rule, scope, value = max(
        qualifying, key=lambda q: (q[0], q[1], _version_key(q[2])))
    return (rule, scope, value, min_qty, pct)


def _resolve(rules, product, customer_id, quantity, at=None) -> _Resolved:
    """Current-version, active, in-window rules for this customer and
    article, reduced to what applies under most-specific-wins."""
    at = at or datetime.now(timezone.utc)
    out = _Resolved()
    discounts: list[Any] = []
    tables: list[Any] = []
    floors: list[Any] = []
    # only versions that have begun (a future one already discounted)
    for rule in _current_versions(rules, at):
        if not rule.active:
            continue
        if rule.customer_id is not None and rule.customer_id != customer_id:
            continue
        valid_to = _aware(getattr(rule, "valid_to", None))
        # an expired Aktion kept discounting forever
        if valid_to is not None and at > valid_to:
            continue
        if rule.rule_type not in EVALUATED_TYPES:
            out.problems.append((rule, (
                f"die Engine wertet nur {', '.join(EVALUATED_TYPES)} aus")))
            continue
        try:
            scope, value = _scope(rule)
            entry: tuple[Any, ...]
            if rule.rule_type in DISCOUNT_SCOPES:
                entry = (rule, scope, value,
                         _pct(rule.params, "discount_pct"))
            elif rule.rule_type == "quantity_break":
                entry = (rule, scope, value, _tiers(rule))
            else:
                entry = (rule, scope, value, _pct(rule.params, "floor_pct"))
        except _Malformed as exc:
            out.problems.append((rule, str(exc)))
            continue
        if not _covers(scope, value, product):
            continue
        {"quantity_break": tables, "floor_margin": floors}.get(
            rule.rule_type, discounts).append(entry)

    if discounts:
        best = max(_specificity(e[0], e[1]) for e in discounts)
        out.discounts = [e for e in discounts
                         if _specificity(e[0], e[1]) == best]
        out.replaced = [e for e in discounts
                        if _specificity(e[0], e[1]) != best]
    if tables:
        best = max(_specificity(e[0], e[1]) for e in tables)
        winners = [e for e in tables if _specificity(e[0], e[1]) == best]
        out.tables = winners
        out.tables_replaced = [e for e in tables
                               if _specificity(e[0], e[1]) != best]
        out.tier = _pick_tier(winners, quantity)
    if floors:
        best = max(_specificity(e[0], e[1]) for e in floors)
        out.floors = [e for e in floors if _specificity(e[0], e[1]) == best]
    return out


def _precedence_alerts(resolved: _Resolved, quantity=None) -> list:
    """Scope decides first (a Rabattgruppe/family
    condition replaces the general discount), so a customer-LESS scoped
    rule — a list-wide Aktion, say — can replace a discount negotiated
    with THIS customer. Deterministic either way, but a human should see
    it: flagged, never silently arbitrated.

    For a Staffel the replacing TABLE decides, not whether one of its
    tiers applies: a family table whose lowest tier the order misses
    still replaced the negotiated table — the worst case (the customer
    loses the whole negotiated Staffel, the line gets 0 %) used to be
    the one case without a flag. The note names what the negotiated
    table would have given at this quantity."""
    alerts = []
    for winners, losers, what in (
            (resolved.discounts, resolved.replaced, "Rabatt"),
            (resolved.tables, resolved.tables_replaced, "Staffel")):
        if not winners or any(getattr(w[0], "customer_id", None)
                              is not None for w in winners):
            continue
        negotiated = [e for e in losers
                      if getattr(e[0], "customer_id", None) is not None]
        if not negotiated:
            continue
        names = [e[0].name for e in negotiated]
        winner = (resolved.tier[0] if what == "Staffel" and resolved.tier
                  else winners[0][0]).name
        note = (f"{what}: allgemeine Regel '{winner}' ersetzt die "
                f"Kundenkondition {', '.join(names)}")
        if what == "Staffel":
            parts = []
            if resolved.tier is None:
                parts.append("bei dieser Menge greift keine Stufe")
            own = _pick_tier(negotiated, quantity)
            if own is not None:
                parts.append(f"Kundenstaffel hätte ab {fmt_pct(own[3])}: "
                             f"{fmt_pct(own[4])} % ergeben")
            if parts:
                note += f" ({'; '.join(parts)})"
        alerts.append({
            "kind": "rule_precedence", "rule": winner,
            "replaced": names, "note": note + " — bitte prüfen",
        })
    return alerts


def _pick_floor(resolved: _Resolved, default_pct) -> tuple[float, str]:
    """Two floors on the same tier: the HIGHER one guards (a guard that
    fires too often costs a glance; one that stays silent costs margin)."""
    if not resolved.floors:
        return float(default_pct), "Standard"
    rule, _, _, pct = max(resolved.floors,
                          key=lambda e: (e[3], _version_key(e[0])))
    return float(pct), rule.name


def resolve_margin_floor(rules, product, customer_id,
                         default_pct: float = 15.0,
                         at=None) -> tuple[float, str]:
    """(floor_pct, source) for this article and customer — the most
    specific live floor_margin rule, else the configured default."""
    return _pick_floor(_resolve(rules, product, customer_id, None, at),
                       default_pct)


def evaluate_guards(effective_unit, discount_pct, product,
                    margin_floor_pct: float = 15.0,
                    discount_alert_pct: float = 20.0, *,
                    cost: Cost | None = None,
                    floor_source: str = "Standard") -> list:
    """The floor/anomaly guards, on whatever price actually reaches the
    customer. Shared so a reviewer's manual override is guarded exactly
    like an engine price — an override used to bypass both guards, which
    is precisely the case a margin floor exists for."""
    alerts = []
    if float(discount_pct) > discount_alert_pct:
        alerts.append({
            "kind": "discount_anomaly", "discount_pct": float(discount_pct),
            "threshold_pct": discount_alert_pct,
        })
    if cost is None and product is not None \
            and getattr(product, "cost_price", None):
        cost = Cost(product.cost_price, "Katalog")
    if cost is not None and cost.price:
        margin_pct = ((effective_unit - cost.price)
                      / effective_unit * 100 if effective_unit else Decimal(0))
        if float(margin_pct) < margin_floor_pct:
            alerts.append({
                "kind": "margin_floor", "margin_pct": round(float(margin_pct), 1),
                "floor_pct": margin_floor_pct, "floor_source": floor_source,
                "cost": float(cost.price), "cost_source": cost.source,
            })
    return alerts


def price_line(product, quantity, rules, *, customer_id=None,
               margin_floor_pct: float = 15.0,
               discount_alert_pct: float = 20.0, at=None,
               cost: Cost | None = None) -> PricedLine:
    """margin_floor_pct is the DEFAULT floor; a floor_margin rule that
    covers this article overrides it. cost=None falls back to the
    product's own cost_price snapshot."""
    list_price = product.list_price
    quantity = Decimal(str(quantity if quantity is not None else 1))

    resolved = _resolve(rules, product, customer_id, quantity, at)
    remaining = Decimal(1)
    applied, replaced = [], []
    for rule, scope, value, pct in resolved.replaced:
        replaced.append({"rule": rule.name, "type": rule.rule_type,
                         "pct": float(pct), "scope": scope,
                         "scope_value": value})
    replaced_text = ", ".join(f"{r.name} {fmt_pct(p)} %"
                              for r, _, _, p in resolved.replaced)
    for index, (rule, scope, value, pct) in enumerate(resolved.discounts):
        remaining *= (Decimal(1) - pct / 100)
        note = f"{_label(scope, value, rule)}: {fmt_pct(pct)} %"
        if index == 0 and replaced_text:
            note += f" ersetzt {replaced_text}"
        applied.append({"rule": rule.name, "type": rule.rule_type,
                        "pct": float(pct), "scope": scope,
                        "scope_value": value,
                        "version": getattr(rule, "version", 1) or 1,
                        "note": note})
    if resolved.tier is not None:
        rule, scope, value, min_qty, pct = resolved.tier
        remaining *= (Decimal(1) - pct / 100)
        note = (f"{_staffel_label(rule.name)} ab {fmt_pct(min_qty)}: "
                f"{fmt_pct(pct)} %")
        if resolved.tables_replaced:
            note += " ersetzt " + ", ".join(
                _staffel_label(e[0].name) for e in resolved.tables_replaced)
        applied.append({"rule": rule.name, "type": rule.rule_type,
                        "pct": float(pct), "scope": scope,
                        "scope_value": value, "min_qty": float(min_qty),
                        "version": getattr(rule, "version", 1) or 1,
                        "note": note})
    for rule, scope, value, _tiers in resolved.tables_replaced:
        replaced.append({"rule": rule.name, "type": rule.rule_type,
                         "scope": scope, "scope_value": value})

    # the STORED discount (2 places, rounded half up like the Numeric
    # column) is the one the price is computed from: mail, PDF and ERP
    # export rebuild the net unit price as list x (1 - Rabatt), and a
    # total from the unrounded stack (10 % + 5 % + Staffel 3 % = 17,065 %
    # stored as 17,06: 829,40 x 50 next to a Gesamt of 41.467,50) did
    # not add up on the customer's documents
    discount_pct = ((Decimal(1) - remaining) * 100).quantize(
        CENT, ROUND_HALF_UP)
    effective_unit = net_unit_price(list_price, discount_pct)
    line_total = (effective_unit * quantity).quantize(CENT, ROUND_HALF_UP)

    alerts = []
    for rule, reason in resolved.problems:
        alerts.append({
            "kind": "rule_not_evaluated", "rule": rule.name,
            "type": rule.rule_type,
            "note": (f"Preisregel '{rule.name}' vom Typ {rule.rule_type} "
                     f"wurde NICHT angewendet — {reason}."),
        })
    alerts.extend(_precedence_alerts(resolved, quantity))
    floor_pct, floor_source = _pick_floor(resolved, margin_floor_pct)
    if cost is None and getattr(product, "cost_price", None):
        cost = Cost(product.cost_price, "Katalog")
    alerts.extend(evaluate_guards(effective_unit, discount_pct, product,
                                  floor_pct, discount_alert_pct,
                                  cost=cost, floor_source=floor_source))

    applied_rules = {"rules": applied, "alerts": alerts,
                     "margin_floor": {"pct": floor_pct,
                                      "source": floor_source}}
    if replaced:
        applied_rules["replaced"] = replaced
    if cost is not None:
        applied_rules["cost"] = {"price": float(cost.price),
                                 "source": cost.source}
    return PricedLine(
        unit_price=list_price, discount_pct=discount_pct,
        line_total=line_total, applied_rules=applied_rules, alerts=alerts,
        margin_floor_pct=floor_pct, floor_source=floor_source,
    )


# ------------------------------------------------------ discount history

@dataclass(frozen=True)
class HistoryEntry:
    """One line of a quote the customer actually RECEIVED."""
    article_no: str | None
    rabattgruppe: str | None
    family: str | None
    pct: Decimal                 # effective discount vs list price
    sent_at: datetime
    ref: str = ""                # deterministic tie-break (quote id, line)


def effective_discount_pct(list_price, unit_price, discount_pct) -> Decimal:
    """What the customer actually got relative to the LIST price — a
    reviewer's unit-price override is a discount too, so comparing the
    rule discount alone would hide exactly the negotiated deals."""
    discount = Decimal(str(discount_pct or 0))
    if not list_price:
        return discount.quantize(CENT)
    net = Decimal(str(unit_price)) * (1 - discount / 100)
    return ((1 - net / Decimal(str(list_price))) * 100).quantize(
        CENT, ROUND_HALF_UP)


_BASES = (("article", "article_no", "dieser Artikel"),
          ("rabattgruppe", "rabattgruppe", "Rabattgruppe {}"),
          ("family", "product_family", "Familie {}"),
          ("customer", None, "alle Artikel"))


def discount_history_alert(history, product, current_pct, *,
                           threshold_pp: float = 3.0,
                           window: int = 3) -> dict | None:
    """Compare this line's effective discount with what the same customer
    received before: same article first, else same Rabattgruppe, else
    same family, else the customer's recent lines overall. The reference
    is the median of the newest `window` lines on the first basis that
    has any. Deterministic; flags, never re-prices."""
    current = Decimal(str(current_pct)).quantize(CENT)
    ordered = sorted(history, key=lambda e: (e.sent_at, e.ref), reverse=True)
    field_of = {"article_no": "article_no", "rabattgruppe": "rabattgruppe",
                "product_family": "family"}
    matched = None
    for basis, attr, label in _BASES:
        if attr is None:
            entries = ordered
        else:
            own = _key(getattr(product, attr, None))
            if not own:
                continue
            entries = [e for e in ordered
                       if _key(getattr(e, field_of[attr])) == own]
        entries = entries[:max(1, int(window))]
        if entries:
            matched = (basis, attr, label, entries)
            break
    if matched is None:
        return None
    basis, attr, label, entries = matched
    reference = Decimal(median([e.pct for e in entries])).quantize(CENT)
    if abs(current - reference) <= Decimal(str(threshold_pp)):
        return None
    shown = label.format(getattr(product, attr, "") if attr else "")
    pcts = [fmt_pct(e.pct) for e in entries]
    if len(set(pcts)) == 1:
        history_text = f"{len(entries)}× {pcts[0]} % ({shown})"
    else:
        history_text = (" · ".join(f"{p} %" for p in pcts)
                        + f" ({shown}, Median {fmt_pct(reference)} %)")
    return {
        "kind": "discount_history", "current_pct": float(current),
        "reference_pct": float(reference), "basis": basis,
        "count": len(entries),
        "history_pcts": [float(e.pct) for e in entries],
        "threshold_pp": float(threshold_pp),
        "note": (f"Kunde erhielt zuletzt {history_text} — aktuell "
                 f"{fmt_pct(current)} %"),
    }
