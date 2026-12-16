"""Price-rule loader for the conditions workshop (brief M5 / pilot W1):
a readable YAML (or JSON) file in, versioned price_rule rows out.

    python -m scripts.import_price_rules config/price_rules.yaml --dry-run
    python -m scripts.import_price_rules config/price_rules.yaml
    python -m scripts.import_price_rules ... --retire-missing

File shape (see config/price_rules.example.yaml):

    rules:
      - name: Stammrabatt Bauhaus
        customer: "10023"        # ERP-Kundennummer; weglassen = alle Kunden
        type: discount           # discount | quantity_break | floor_margin
        scope: rabattgruppe      # all | rabattgruppe | family | article
        rabattgruppe: "AKE"      # the scope key: rabattgruppe/family/article_no
        discount_pct: 35         # quantity_break: tiers; floor_margin: floor_pct
        valid_from: 2026-10-01   # optional, Wiener Kalendertag (inklusive)
        valid_to: 2026-12-31     # optional, inklusive

Everything is validated before anything is written (one error = nothing
applied). Rules are versioned, never mutated: identity is (rule type,
name, customer); a changed rule is INSERTED as the next version, an
unchanged one is left alone, a new one starts at v1. A change with a
valid_from in the future takes over on that day; until then the version
in force keeps applying (the plan says which). Rules in the
database that the file does not mention stay active and are listed —
--retire-missing supersedes them with an inactive version instead.
--dry-run prints the diff against the active rules and writes nothing.
"""

import argparse
import json
import pathlib
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from app import normalization
from app.models import CatalogImportBatch, CatalogProduct, Customer, PriceRule
from app.pricing import _current_versions, _version_key
from app.time_utils import VIENNA

FILE_TYPES = ("discount", "quantity_break", "floor_margin")
SCOPES = ("all", "rabattgruppe", "family", "article")
SCOPE_KEY = {"rabattgruppe": "rabattgruppe", "family": "family",
             "article": "article_no"}
DISCOUNT_TYPE = {"all": "customer_discount", "family": "family_discount",
                 "rabattgruppe": "rabattgruppe_discount",
                 "article": "article_discount"}
FAMILY_SLUGS = frozenset(slug for _, slug in normalization.FAMILY_TERMS)
ALLOWED_KEYS = frozenset((
    "name", "customer", "type", "scope", "rabattgruppe", "family",
    "article_no", "discount_pct", "floor_pct", "tiers", "valid_from",
    "valid_to", "active", "note"))


class RuleFileError(ValueError):
    pass


def _num(value, where, *, low, high, high_inclusive=False) -> Decimal:
    if isinstance(value, bool) or value is None:
        raise RuleFileError(f"{where}: Zahl erwartet")
    try:
        number = Decimal(str(value).replace(",", "."))
    except InvalidOperation as exc:
        raise RuleFileError(f"{where}: '{value}' ist keine Zahl") from exc
    if not number.is_finite() or number < low or (
            number > high if high_inclusive else number >= high):
        raise RuleFileError(f"{where}: {value} außerhalb {low}–{high}")
    return number


def _json_number(number: Decimal):
    # JSONB holds numbers; integral values stay ints like the seed's 12
    return int(number) if number == number.to_integral_value() else float(
        number)


def _code(value, where) -> str:
    # YAML 1.1 reads 012 as octal 10 and NO as False: codes must be
    # quoted strings, or a Rabattgruppe silently becomes another one
    if not isinstance(value, str) or not value.strip():
        raise RuleFileError(f"{where}: bitte als Text in Anführungszeichen "
                            f"angeben (z. B. \"012\")")
    return value.strip()


def _day(value, where, end=False) -> datetime | None:
    if value is None:
        return None
    if isinstance(value, datetime):
        return value if value.tzinfo else value.replace(tzinfo=VIENNA)
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value.strip())
        except ValueError as exc:
            raise RuleFileError(f"{where}: Datum als JJJJ-MM-TT angeben") from exc
    if not isinstance(value, date):
        raise RuleFileError(f"{where}: Datum als JJJJ-MM-TT angeben")
    # a German 'gültig bis 31.12.' includes the 31st: end of that day
    if end:
        return (datetime.combine(value + timedelta(days=1), time(0, 0),
                                 tzinfo=VIENNA) - timedelta(microseconds=1))
    return datetime.combine(value, time(0, 0), tzinfo=VIENNA)


def parse_rule(raw: dict, index: int, customers: dict) -> dict:
    """One file entry -> {identity, rule_type, params, customer_id,
    valid_from, valid_to, active, label}; raises RuleFileError."""
    where = f"Regel {index + 1}"
    if not isinstance(raw, dict):
        raise RuleFileError(f"{where}: Eintrag ist kein Objekt")
    unknown = sorted(set(raw) - ALLOWED_KEYS)
    if unknown:
        raise RuleFileError(f"{where}: unbekannte Felder {', '.join(unknown)}")
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise RuleFileError(f"{where}: 'name' fehlt")
    name = name.strip()
    where = f"Regel '{name}'"
    kind = raw.get("type")
    if kind not in FILE_TYPES:
        raise RuleFileError(f"{where}: 'type' muss einer von "
                            f"{', '.join(FILE_TYPES)} sein")
    scope = raw.get("scope", "all")
    if scope not in SCOPES:
        raise RuleFileError(f"{where}: 'scope' muss einer von "
                            f"{', '.join(SCOPES)} sein")
    customer_id = None
    customer_no = None
    if raw.get("customer") is not None:
        customer_no = _code(raw["customer"], f"{where} customer")
        matches = customers.get(customer_no, [])
        if len(matches) != 1:
            raise RuleFileError(
                f"{where}: Kundennummer {customer_no} "
                + ("nicht gefunden" if not matches else "mehrdeutig"))
        customer_id = matches[0]
    params: dict = {}
    for other_scope, key in SCOPE_KEY.items():
        if other_scope != scope and raw.get(key) is not None:
            raise RuleFileError(f"{where}: '{key}' passt nicht zu "
                                f"scope {scope}")
    if scope != "all":
        key = SCOPE_KEY[scope]
        value = _code(raw.get(key), f"{where} {key}")
        if scope == "family":
            slug = (value.lower() if value.lower() in FAMILY_SLUGS
                    else normalization.scan_family(value))
            if slug is None:
                raise RuleFileError(f"{where}: unbekannte Familie '{value}'")
            value = slug
        params[key] = value
    if kind == "discount":
        rule_type = DISCOUNT_TYPE[scope]
        params["discount_pct"] = _json_number(_num(
            raw.get("discount_pct"), f"{where} discount_pct", low=0,
            high=100))
    elif kind == "floor_margin":
        rule_type = "floor_margin"
        params["floor_pct"] = _json_number(_num(
            raw.get("floor_pct"), f"{where} floor_pct", low=0, high=100))
    else:
        rule_type = "quantity_break"
        tiers = raw.get("tiers")
        if not isinstance(tiers, list) or not tiers:
            raise RuleFileError(f"{where}: 'tiers' (Staffelstufen) fehlt")
        parsed = []
        for n, tier in enumerate(tiers, start=1):
            if not isinstance(tier, dict):
                raise RuleFileError(f"{where} Stufe {n}: Objekt erwartet")
            min_qty = _num(tier.get("min_qty"), f"{where} Stufe {n} min_qty",
                           low=Decimal("0.001"), high=Decimal(10) ** 9)
            pct = _num(tier.get("discount_pct"),
                       f"{where} Stufe {n} discount_pct", low=0, high=100)
            parsed.append((min_qty, pct))
        if len({m for m, _ in parsed}) != len(parsed):
            raise RuleFileError(f"{where}: doppelte Staffelmenge")
        params["tiers"] = [{"min_qty": _json_number(m),
                            "discount_pct": _json_number(p)}
                           for m, p in sorted(parsed)]
    for extra in ("discount_pct", "floor_pct", "tiers"):
        if raw.get(extra) is not None and extra not in params:
            raise RuleFileError(f"{where}: '{extra}' passt nicht zu "
                                f"type {kind}")
    valid_from = _day(raw.get("valid_from"), f"{where} valid_from")
    valid_to = _day(raw.get("valid_to"), f"{where} valid_to", end=True)
    if valid_from and valid_to and valid_to <= valid_from:
        raise RuleFileError(f"{where}: valid_to liegt vor valid_from")
    active = raw.get("active", True)
    if not isinstance(active, bool):
        raise RuleFileError(f"{where}: 'active' muss true/false sein")
    return {"identity": (rule_type, name, customer_id), "name": name,
            "rule_type": rule_type, "params": params,
            "customer_id": customer_id, "customer_no": customer_no,
            "valid_from": valid_from, "valid_to": valid_to,
            "active": active}


def load_rules_file(path: pathlib.Path) -> list:
    text = path.read_text(encoding="utf-8")
    if path.suffix.lower() == ".json":
        data = json.loads(text)
    else:
        import yaml
        data = yaml.safe_load(text)
    if not isinstance(data, dict) or not isinstance(data.get("rules"), list):
        raise RuleFileError("Datei braucht eine Liste 'rules'")
    return data["rules"]


def _canon(value):
    """Comparable form: numbers as Decimal strings, dicts/lists deep."""
    if isinstance(value, dict):
        return {k: _canon(v) for k, v in sorted(value.items())}
    if isinstance(value, list):
        return [_canon(v) for v in value]
    if isinstance(value, (int, float, Decimal)) and not isinstance(value,
                                                                   bool):
        return str(Decimal(str(value)).normalize())
    return value


def _utc(value):
    if value is None:
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _same(current: PriceRule, wanted: dict) -> bool:
    return (_canon(current.params or {}) == _canon(wanted["params"])
            and bool(current.active) == wanted["active"]
            and _utc(current.valid_from) == _utc(wanted["valid_from"])
            and _utc(current.valid_to) == _utc(wanted["valid_to"]))


def describe(rule_type, name, customer_no, params) -> str:
    who = f"Kunde {customer_no}" if customer_no else "alle Kunden"
    if "tiers" in params:
        value = ", ".join(f"ab {t['min_qty']}: {t['discount_pct']} %"
                          for t in params["tiers"])
    elif "floor_pct" in params:
        value = f"Mindestmarge {params['floor_pct']} %"
    else:
        value = f"{params.get('discount_pct')} %"
    scope = next((f"{k}={params[k]}" for k in ("article_no", "rabattgruppe",
                                               "family") if k in params),
                 "alle Artikel")
    return f"{name} ({rule_type}, {who}, {scope}): {value}"


def plan(session, entries: list) -> dict:
    """Validate the whole file and diff it against the current rule
    versions. Raises RuleFileError on the first invalid entry."""
    customers: dict = {}
    for customer in session.execute(select(Customer)).scalars():
        if customer.erp_customer_no:
            customers.setdefault(customer.erp_customer_no.strip(),
                                 []).append(customer.id)
    parsed = [parse_rule(raw, i, customers) for i, raw in enumerate(entries)]
    seen = set()
    for rule in parsed:
        if rule["identity"] in seen:
            raise RuleFileError(f"Regel '{rule['name']}' doppelt (gleicher "
                                f"Typ, Name und Kunde)")
        seen.add(rule["identity"])

    all_rules = session.execute(select(PriceRule)).scalars().all()
    current = {(r.rule_type, r.name, r.customer_id): r
               for r in _current_versions(all_rules)}
    numbers = {cid: no for no, ids in customers.items() for cid in ids}
    out = {"new": [], "changed": [], "unchanged": [], "missing": [],
           "warnings": []}
    for rule in parsed:
        existing = current.get(rule["identity"])
        if existing is None:
            out["new"].append((rule, 1))
        elif _same(existing, rule):
            out["unchanged"].append((rule, existing.version or 1))
        else:
            out["changed"].append((rule, _version_key(existing)[0] + 1,
                                   existing))
    for identity, existing in sorted(current.items(),
                                     key=lambda kv: (kv[0][0], kv[0][1],
                                                     str(kv[0][2]))):
        if identity not in seen and existing.active:
            out["missing"].append((existing, numbers.get(
                existing.customer_id)))

    # a version dated into the future takes over only on its valid_from:
    # until then the version in force today keeps applying — said out
    # loud, so nobody expects the new condition from the import on
    now = datetime.now(timezone.utc)
    in_force = {(r.rule_type, r.name, r.customer_id): r
                for r in _current_versions(all_rules, now)}
    for rule, version, _existing in out["changed"]:
        start = rule["valid_from"]
        if start is None or _utc(start) <= now:
            continue
        before = in_force.get(rule["identity"])
        valid_to = _utc(before.valid_to) if before is not None else None
        if before is None or not before.active or (
                valid_to is not None and valid_to < now):
            meanwhile = "bis dahin gilt keine Version dieser Regel"
        else:
            meanwhile = (f"bis dahin gilt weiter v{before.version or 1}: "
                         + describe(before.rule_type, before.name,
                                    rule["customer_no"],
                                    before.params or {}).split(": ", 1)[-1])
            if valid_to is not None and valid_to < _utc(start):
                meanwhile += (f" (nur bis "
                              f"{valid_to.astimezone(VIENNA):%d.%m.%Y})")
        out["warnings"].append(
            f"Regel '{rule['name']}': v{version} gilt erst ab "
            f"{start.astimezone(VIENNA):%d.%m.%Y} — {meanwhile}")

    # scope keys the ACTIVE catalog does not carry are allowed (the
    # catalog may arrive later) but never silent
    active_batches = [b.id for b in session.execute(
        select(CatalogImportBatch).where(CatalogImportBatch.active)).scalars()]
    for rule in parsed:
        params = rule["params"]
        for key, column in (("rabattgruppe", CatalogProduct.rabattgruppe),
                            ("article_no", CatalogProduct.article_no),
                            ("family", CatalogProduct.product_family)):
            if key not in params:
                continue
            hit = session.execute(
                select(CatalogProduct.id).where(
                    CatalogProduct.import_batch_id.in_(active_batches),
                    column == params[key]).limit(1)).first()
            if hit is None:
                out["warnings"].append(
                    f"Regel '{rule['name']}': {key} {params[key]} kommt im "
                    f"aktiven Katalog nicht vor")
    return out


def print_plan(result: dict) -> None:
    for rule, _version in result["new"]:
        print("+ NEU        v1  " + describe(rule["rule_type"], rule["name"],
                                            rule["customer_no"],
                                            rule["params"]))
    for rule, version, existing in result["changed"]:
        print(f"~ GEÄNDERT   v{version}  " + describe(
            rule["rule_type"], rule["name"], rule["customer_no"],
            rule["params"])
              + f"  (bisher v{existing.version or 1}: " + describe(
            existing.rule_type, existing.name, rule["customer_no"],
            existing.params or {}).split(": ", 1)[-1]
              + ("" if rule["active"] else ", wird deaktiviert") + ")")
    for rule, version in result["unchanged"]:
        print(f"= unverändert v{version}  " + describe(
            rule["rule_type"], rule["name"], rule["customer_no"],
            rule["params"]))
    for existing, customer_no in result["missing"]:
        print("- nicht in Datei  " + describe(
            existing.rule_type, existing.name, customer_no,
            existing.params or {}))
    for warning in result["warnings"]:
        print(f"! {warning}")
    print(f"{len(result['new'])} neu, {len(result['changed'])} geändert, "
          f"{len(result['unchanged'])} unverändert, "
          f"{len(result['missing'])} nicht in der Datei")


def apply(session, result: dict, retire_missing: bool = False) -> int:
    """INSERT-only: new rules as v1, changed ones as the next version,
    missing ones (only with retire_missing) as an inactive next
    version. Returns the number of rows inserted."""
    inserted = 0
    for rule, _version in result["new"]:
        session.add(PriceRule(
            name=rule["name"], rule_type=rule["rule_type"],
            params=rule["params"], customer_id=rule["customer_id"],
            version=1, active=rule["active"], valid_from=rule["valid_from"],
            valid_to=rule["valid_to"]))
        inserted += 1
    for rule, version, _existing in result["changed"]:
        session.add(PriceRule(
            name=rule["name"], rule_type=rule["rule_type"],
            params=rule["params"], customer_id=rule["customer_id"],
            version=version, active=rule["active"],
            valid_from=rule["valid_from"], valid_to=rule["valid_to"]))
        inserted += 1
    if retire_missing:
        for existing, _ in result["missing"]:
            # retired NOW: an inactive version only retires its
            # predecessors once it has begun, so it carries no valid_from
            # (copying a future-dated newest version's would keep the
            # version in force today discounting until that date)
            session.add(PriceRule(
                name=existing.name, rule_type=existing.rule_type,
                params=existing.params, customer_id=existing.customer_id,
                version=_version_key(existing)[0] + 1, active=False,
                valid_from=None, valid_to=None))
            inserted += 1
    session.flush()
    return inserted


def run(path: pathlib.Path, dry_run: bool = False,
        retire_missing: bool = False) -> dict:
    from app.db import SessionLocal
    entries = load_rules_file(path)
    session = SessionLocal()
    try:
        result = plan(session, entries)
        print_plan(result)
        if dry_run:
            print("Probelauf: nichts geschrieben")
            return result
        inserted = apply(session, result, retire_missing)
        session.commit()
        print(f"{inserted} Regel-Version(en) eingefügt")
        result["inserted"] = inserted
        return result
    finally:
        session.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("path", type=pathlib.Path,
                    help="Preisregel-Datei (.yaml/.yml/.json)")
    ap.add_argument("--dry-run", action="store_true",
                    help="Diff gegen die aktiven Regeln zeigen, nichts "
                         "schreiben")
    ap.add_argument("--retire-missing", action="store_true",
                    help="aktive Regeln, die die Datei nicht nennt, durch "
                         "eine inaktive Version ablösen")
    args = ap.parse_args()
    try:
        run(args.path, args.dry_run, args.retire_missing)
    except RuleFileError as exc:
        raise SystemExit(f"Regeldatei ungültig — nichts geschrieben: {exc}") from exc
