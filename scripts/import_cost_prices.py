"""Einkaufspreise (EK) into the catalog_cost_price overlay — the path
that makes the margin floor fire on a real catalog (the ARI batch carries
0/1827 cost prices; DATANORM price files have no EK at all).

    python -m scripts.import_cost_prices <ek.csv|.xlsx> \
        [--mapping config/catalog_mapping.json] \
        [--article-column Artikelnummer] [--cost-column EK-Preis] \
        [--valid-from 2026-10-01] [--dry-run]

Design choice (P6, 2026-09-25): a versioned INSERT-only overlay keyed by
article_no, NOT a new catalog batch per EK update. Batches are immutable
and pinned (matching runs against exactly one); purchase prices change
far more often than catalogs and usually arrive as their own ERP export.
Every run inserts new rows (one import_run id per file); nothing is ever
updated — pricing reads the newest row valid at quote time, and the
newest evidence wins against a batch's own cost_price snapshot (see
quoting.resolve_cost). A catalog export WITH an EK column still sets that
snapshot through scripts.import_catalog.

Never guessed: an article number listed twice with different EK values
is skipped entirely, zero/negative/unreadable values are skipped, an
unknown price unit is skipped; all counted in the report.

"Currently effective" means what pricing would judge against at the
list's valid-from: resolve_cost over the article in the newest active
batch, overlay against that batch's snapshot. Comparing against the
newest overlay row alone reported a list as 'unverändert' when it
equalled an older overlay row that a newer catalog snapshot already
shadowed, and the operator's newest EK was dropped. A row is skipped only
when an EK-list row with the same value is in force; a value that takes
over from a catalog snapshot is inserted and reported as 'ersetzt
Katalog-EK' (a snapshot dies with its batch, the overlay row does not).
A list valid from before the catalog snapshot's import stays shadowed by
it: inserted, and warned about.
"""

import argparse
import pathlib
import uuid
from datetime import date, datetime, time, timezone
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select

from app.models import CatalogCostPrice, CatalogImportBatch, CatalogProduct
from app.pricing import Cost
from app.time_utils import VIENNA
from scripts.import_catalog import (
    DEFAULT_PRICE_UNITS,
    MappingError,
    _cell,
    load_mapping,
    parse_number,
    read_table,
)

CENT = Decimal("0.01")


def parse_valid_from(value) -> datetime:
    """'2026-10-01' -> 00:00 Vienna that day (the day an EK list says it
    applies from is a local calendar day); None -> now."""
    if not value:
        return datetime.now(timezone.utc)
    day = value if isinstance(value, date) else date.fromisoformat(value)
    return datetime.combine(day, time(0, 0), tzinfo=VIENNA)


def read_costs(path: pathlib.Path, mapping: dict) -> tuple[dict, dict]:
    """{article_no: Decimal cost per piece} + report counts."""
    columns = mapping["columns"]
    decimal = mapping.get("decimal", ",")
    price_units = {str(k).strip(): v for k, v in
                   (mapping.get("price_units") or DEFAULT_PRICE_UNITS).items()}
    rows = read_table(path, {**mapping, "columns": {
        k: v for k, v in columns.items()
        if k in ("article_no", "cost_price", "price_unit") and v}})
    report = {"rows": len(rows), "incomplete": 0, "bad_cost": 0,
              "unknown_price_unit": 0, "conflicting": []}
    costs: dict = {}
    for row in rows:
        article_no = _cell(row.get(columns["article_no"]))
        try:
            cost = parse_number(row.get(columns["cost_price"]), decimal)
        except ValueError:
            report["bad_cost"] += 1
            continue
        if not article_no or cost is None:
            report["incomplete"] += 1
            continue
        if cost <= 0:
            report["bad_cost"] += 1
            continue
        unit_header = columns.get("price_unit")
        price_unit = price_units.get(
            _cell(row.get(unit_header)) if unit_header else "")
        if price_unit is None:
            report["unknown_price_unit"] += 1
            continue
        cost = (cost / Decimal(str(price_unit))).quantize(CENT, ROUND_HALF_UP)
        if article_no in costs and costs[article_no] != cost:
            if article_no not in report["conflicting"]:
                report["conflicting"].append(article_no)
            continue
        costs[article_no] = cost
    for article_no in report["conflicting"]:
        costs.pop(article_no, None)
    return costs, report


def current_costs(session, article_nos, at) -> dict:
    """Newest overlay row valid at `at`, per article."""
    current = {}
    for row in session.execute(
            select(CatalogCostPrice)
            .where(CatalogCostPrice.article_no.in_(list(article_nos)),
                   CatalogCostPrice.valid_from <= at)
            .order_by(CatalogCostPrice.article_no,
                      CatalogCostPrice.valid_from.desc(),
                      CatalogCostPrice.created_at.desc(),
                      CatalogCostPrice.id.desc())).scalars():
        current.setdefault(row.article_no, row.cost_price)
    return current


def effective_costs(session, article_nos, at) -> tuple[dict, dict]:
    """({article_no: Cost in force at `at`}, {article_no: product}).
    The rule pricing applies (quoting.resolve_cost) over the article in
    the newest active batch that carries it; an article no active batch
    carries has only the overlay."""
    from app.quoting import resolve_cost
    products: dict = {}
    for product in session.execute(
            select(CatalogProduct)
            .join(CatalogImportBatch,
                  CatalogImportBatch.id == CatalogProduct.import_batch_id)
            .where(CatalogImportBatch.active,
                   CatalogProduct.article_no.in_(list(article_nos)))
            .order_by(CatalogImportBatch.created_at.desc(),
                      CatalogImportBatch.id.desc(),
                      CatalogProduct.id)).scalars():
        products.setdefault(product.article_no, product)
    overlay = current_costs(session, article_nos, at)
    effective = {}
    for article_no in article_nos:
        product = products.get(article_no)
        if product is not None:
            cost = resolve_cost(session, product, at)
        elif article_no in overlay:
            cost = Cost(overlay[article_no], "EK-Liste")
        else:
            cost = None
        if cost is not None:
            effective[article_no] = cost
    return effective, products


def _shadowed_by_snapshot(session, product, at) -> bool:
    """A row valid from `at` loses to this product's snapshot (newest
    evidence wins: its batch was imported after `at`)."""
    if product is None or not product.cost_price:
        return False
    batch = session.get(CatalogImportBatch, product.import_batch_id)
    return batch is not None and batch.created_at > at


def run(path: pathlib.Path, mapping: dict, valid_from=None,
        dry_run: bool = False) -> dict:
    from app.db import SessionLocal
    costs, report = read_costs(path, mapping)
    effective_at = parse_valid_from(valid_from)
    session = SessionLocal()
    try:
        current, products = effective_costs(session, costs, effective_at)
        new, changed, over_catalog, unchanged = [], [], [], []
        for article_no in sorted(costs):
            old = current.get(article_no)
            if old is None:
                new.append(article_no)
            elif old.source == "Katalog":
                # in force is a batch snapshot, not an EK-list row: the
                # list takes over, equal value or not
                over_catalog.append(article_no)
            elif old.price != costs[article_no]:
                changed.append(article_no)
            else:
                unchanged.append(article_no)
        insert = new + changed + over_catalog
        shadowed = sorted(a for a in insert if _shadowed_by_snapshot(
            session, products.get(a), effective_at))
        unknown = sorted(set(costs) - set(products))
        summary = {"new": len(new), "changed": len(changed),
                   "replaces_catalog": len(over_catalog),
                   "unchanged": len(unchanged), "unknown": len(unknown),
                   "shadowed": len(shadowed),
                   **{k: v for k, v in report.items() if k != "conflicting"},
                   "conflicting": len(report["conflicting"])}
        for article_no in changed[:20]:
            print(f"~ {article_no}: {current[article_no].price} -> "
                  f"{costs[article_no]}")
        for article_no in over_catalog[:20]:
            print(f"~ {article_no}: Katalog-EK {current[article_no].price} "
                  f"-> {costs[article_no]}")
        for article_no in new[:20]:
            print(f"+ {article_no}: {costs[article_no]}")
        print(f"EK-Liste {path.name}: {len(new)} neu, {len(changed)} "
              f"geändert, {len(over_catalog)} ersetzt Katalog-EK, "
              f"{len(unchanged)} unverändert; "
              f"{len(unknown)} nicht im aktiven Katalog; "
              f"{report['bad_cost']} unlesbar/<=0, "
              f"{report['unknown_price_unit']} unbekannte Preiseinheit, "
              f"{report['incomplete']} unvollständig")
        if shadowed:
            print(f"WARNUNG: {len(shadowed)} Artikelnummer(n) gelten ab "
                  f"{effective_at.astimezone(VIENNA):%d.%m.%Y}, vor dem "
                  f"Import des Katalogs mit eigenem EK; dessen EK bleibt "
                  f"maßgeblich (neuester Stand gewinnt): "
                  f"{', '.join(shadowed[:10])}")
        if report["conflicting"]:
            print(f"WARNUNG: {len(report['conflicting'])} Artikelnummer(n) "
                  f"mit widersprüchlichen EK-Werten übersprungen: "
                  f"{', '.join(report['conflicting'][:10])}")
        if dry_run:
            print("Probelauf: nichts geschrieben")
            return summary
        run_id = uuid.uuid4()
        for article_no in insert:
            session.add(CatalogCostPrice(
                article_no=article_no, cost_price=costs[article_no],
                valid_from=effective_at, source_filename=path.name[:255],
                import_run=run_id))
        session.commit()
        summary["import_run"] = str(run_id)
        return summary
    finally:
        session.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("path", type=pathlib.Path, help="EK-Liste (.csv/.xlsx)")
    ap.add_argument("--mapping", help="Spalten-Mapping (JSON) wie beim "
                                      "Katalogimport; nutzt article_no, "
                                      "cost_price, price_unit")
    ap.add_argument("--article-column", default=None)
    ap.add_argument("--cost-column", default=None)
    ap.add_argument("--delimiter", default=None)
    ap.add_argument("--decimal", default=None, choices=[",", "."])
    ap.add_argument("--valid-from", default=None,
                    help="gültig ab (YYYY-MM-DD, Wiener Ortszeit); "
                         "Standard: sofort")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    try:
        if args.mapping:
            mapping = load_mapping(args.mapping)
        else:
            mapping = {"columns": {"article_no": "Artikelnummer",
                                   "name": "Artikelnummer",
                                   "cost_price": "EK-Preis"}}
        columns = dict(mapping["columns"])
        if args.article_column:
            columns["article_no"] = args.article_column
        if args.cost_column:
            columns["cost_price"] = args.cost_column
        if not columns.get("cost_price"):
            raise MappingError("keine EK-Spalte (cost_price) angegeben")
        mapping = {**mapping, "columns": columns}
        if args.delimiter:
            mapping["delimiter"] = args.delimiter
        if args.decimal:
            mapping["decimal"] = args.decimal
        run(args.path, mapping, args.valid_from, args.dry_run)
    except MappingError as exc:
        raise SystemExit(f"Mapping-Fehler: {exc}") from exc
