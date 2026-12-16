"""Generic catalog importer for ERP exports (CSV/XLSX) — the path for
pilots whose supplier data does not arrive as DATANORM.

    python -m scripts.import_catalog <export.csv|.xlsx> \
        --mapping config/catalog_mapping.json [--activate] [--dry-run]

The mapping (JSON, see config/catalog_mapping.example.json) names the
file's columns for article_no, name and optionally description,
list_price, cost_price, unit, price_unit, rabattgruppe, family, dn, pn,
werkstoff, anschluss, t_max. Numbers are read in German notation by
default ('1.234,56'); money stays Decimal end to end. t_max (the
article's maximum operating temperature in °C, e.g. '120', '120 °C',
'max. 120 °C') becomes the matcher's T-max (attributes['t_max_c']);
without it a position that states a temperature can never auto-match
the article ('T-max nicht im Katalog — prüfen').

Enrichment reuses the DATANORM importer's `enrich` over the name and
description — the SAME shared scans (family keywords with the accessory
guard, anschluss consume-scan, werkstoff clauses, DN/PN) — and treats
the structured columns as the higher evidence tier. Where a column and
the name disagree the attribute is NOT written and the conflict lands in
the description (flag, never guess). An accessory name ("Dichtungssatz
für Absperrklappe", "Handhebel DN100") never takes a valve family, not
even from a family column: ERP product groups routinely file spares
under the valve they belong to, and the matcher could auto-choose a
gasket set as the Absperrklappe.

Rows are never guessed into shape: a row without article number or
name is skipped, an unparseable or non-positive price leaves the article
honestly unpriced, an unknown price unit likewise, and an article number
that appears with CONFLICTING content is skipped entirely (which row is
right is unknowable here) — every such case is counted in the report and
the batch notes. A new batch is INACTIVE by default (the pinned batch
keeps serving matching); --activate makes it the newest active batch.
"""

import argparse
import csv
import io
import json
import pathlib
import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from sqlalchemy import delete, func, select

from app import normalization
from app.models import (
    CatalogImportBatch,
    CatalogProduct,
    MatchCandidate,
    QuoteLine,
    TenderPosition,
)
from app.normalization import (
    AMBIGUOUS,
    OK,
    normalize_anschluss,
    normalize_dn,
    normalize_pn,
    normalize_temperatur,
    normalize_werkstoff,
)
from scripts.import_datanorm import (
    _ACCESSORY_FOLDED,
    _DN_RANGE_RE,
    _FAMILY_FOLDED,
    enrich,
)

CENT = Decimal("0.01")
FIELDS = ("article_no", "name", "description", "list_price", "cost_price",
          "unit", "price_unit", "rabattgruppe", "family", "dn", "pn",
          "werkstoff", "anschluss", "t_max")
REQUIRED = ("article_no", "name")
# ERP exports state the price unit as the NUMBER of pieces the price
# covers; DATANORM-style codes can be mapped in the config instead
DEFAULT_PRICE_UNITS = {"": 1, "0": 1, "1": 1, "10": 10, "100": 100,
                       "1000": 1000}
FAMILY_SLUGS = frozenset(slug for _, slug in normalization.FAMILY_TERMS)
SOURCE_PREFIX = "KATALOG "


class MappingError(ValueError):
    pass


def load_mapping(path) -> dict:
    mapping = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
    columns = mapping.get("columns")
    if not isinstance(columns, dict):
        raise MappingError("Mapping braucht ein Objekt 'columns'")
    unknown = sorted(set(columns) - set(FIELDS))
    if unknown:
        # a typo ('listprice') must die here, not silently import an
        # unpriced catalog
        raise MappingError(f"Unbekannte Zielfelder in 'columns': "
                           f"{', '.join(unknown)} (erlaubt: "
                           f"{', '.join(FIELDS)})")
    missing = [f for f in REQUIRED if not columns.get(f)]
    if missing:
        raise MappingError(f"Pflicht-Spalten fehlen im Mapping: "
                           f"{', '.join(missing)}")
    decimal = mapping.get("decimal", ",")
    if decimal not in (",", "."):
        raise MappingError("'decimal' muss ',' oder '.' sein")
    return mapping


def parse_number(raw, decimal: str = ",") -> Decimal | None:
    """'1.234,56' -> Decimal('1234.56') (decimal=','), '1,234.56' with
    decimal='.'; native numbers from XLSX pass through str(). Blank ->
    None; anything else unparseable raises ValueError."""
    if raw is None:
        return None
    if isinstance(raw, bool):
        raise ValueError(str(raw))
    if isinstance(raw, (int, float, Decimal)):
        value = Decimal(str(raw))
    else:
        text = (str(raw).replace(" ", "").replace(" ", "")
                .replace("€", "").replace("EUR", "").strip())
        if not text:
            return None
        thousands = "." if decimal == "," else ","
        text = text.replace(thousands, "").replace(decimal, ".")
        try:
            value = Decimal(text)
        except InvalidOperation as exc:
            raise ValueError(str(raw)) from exc
    if not value.is_finite():
        raise ValueError(str(raw))
    return value


def _cell(value) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))      # XLSX stores article no 4711 as 4711.0
    return str(value).strip()


def read_table(path: pathlib.Path, mapping: dict) -> list[dict]:
    """Rows as {header: value}; header row per mapping (1-based)."""
    header_row = int(mapping.get("header_row", 1))
    if path.suffix.lower() in (".xlsx", ".xlsm"):
        import openpyxl
        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
        sheet = (book[mapping["sheet"]] if mapping.get("sheet")
                 else book.active)
        rows = [list(r) for r in sheet.iter_rows(values_only=True)]
        book.close()
    else:
        raw = path.read_bytes()
        encoding = mapping.get("encoding", "auto")
        if encoding == "auto":
            # Windows ERP exports are cp1252 as often as UTF-8: strict
            # UTF-8 first (a BOM included), cp1252 only when that fails
            try:
                text = raw.decode("utf-8-sig")
            except UnicodeDecodeError:
                text = raw.decode("cp1252")
        else:
            text = raw.decode(encoding)
        rows = list(csv.reader(io.StringIO(text),
                               delimiter=mapping.get("delimiter", ";")))
    if len(rows) < header_row:
        return []
    header = [_cell(c) for c in rows[header_row - 1]]
    columns = mapping["columns"]
    absent = sorted(c for c in columns.values() if c and c not in header)
    if absent:
        raise MappingError(f"Spalten nicht in der Datei: {', '.join(absent)}"
                           f" (Kopfzeile: {', '.join(h for h in header if h)})")
    out = []
    for row in rows[header_row:]:
        if not any(_cell(c) for c in row):
            continue
        out.append({h: (row[i] if i < len(row) else None)
                    for i, h in enumerate(header) if h})
    return out


def is_accessory_name(name: str) -> bool:
    """The DATANORM accessory rule, as a predicate: an accessory word
    before the first family term (or with no family term at all) means
    the article is a part FOR a valve, not the valve."""
    folded = normalization.fold_text(name)
    accessory_at = min((folded.find(w) for w in _ACCESSORY_FOLDED
                        if folded.find(w) != -1), default=-1)
    if accessory_at == -1:
        return False
    family_at = min((folded.find(k) for k, _ in _FAMILY_FOLDED
                     if folded.find(k) != -1), default=-1)
    return family_at == -1 or accessory_at < family_at


def _family_from_column(value: str, family_values: dict) -> str | None:
    if not value:
        return None
    mapped = {k.strip().casefold(): v for k, v in family_values.items()}
    if value.strip().casefold() in mapped:
        return mapped[value.strip().casefold()] or None
    if value.strip().lower() in FAMILY_SLUGS:
        return value.strip().lower()
    return normalization.scan_family(value)


def _structured(field: str, raw: str):
    """(value, note) from a structured column — value None when blank or
    not unambiguously interpretable (then the note says why)."""
    if not raw:
        return None, None
    if field == "dn":
        norm = normalize_dn(raw)
    elif field == "pn":
        norm = normalize_pn(raw)
        if norm.status == AMBIGUOUS:
            # a dual rating on the CATALOG side covers both classes (the
            # DATANORM 'PN 25/40' rule): list, conjunctive in the matcher
            return sorted(norm.candidates), None
    elif field == "werkstoff":
        norm = normalize_werkstoff(raw)
    else:
        norm = normalize_anschluss(raw)
    if norm.status == OK:
        return norm.value, None
    label = {"dn": "DN", "pn": "PN", "werkstoff": "Werkstoff",
             "anschluss": "Anschluss"}[field]
    return None, f"{label}-Spalte nicht eindeutig: {raw}"


def _t_max(raw: str):
    """(T-max in °C, note) from the t_max column, read by the shared
    German temperature reader. Only a MAXIMUM is written: a single
    number ('120', '120,5 °C') or a stated max ('max. 120 °C', 'bis 120
    Grad'). A range or a minimum in a T-max column is not a max we may
    shorten to one number (its lower end would be lost) — flagged."""
    if not raw:
        return None, None
    norm = normalize_temperatur(raw)
    if norm.status == OK:
        lo, hi = norm.value
        if hi is not None and (lo is None or lo == hi):
            return hi, None
    return None, f"T-max-Spalte nicht eindeutig: {raw}"


def _name_t_max(name: str):
    """A maximum temperature the article NAME states ('… bis 130 °C'),
    else None — the evidence a T-max column is checked against."""
    if not re.search(r"°|\bgrad\b", name, re.I):
        return None
    norm = normalize_temperatur(name)
    return norm.value[1] if norm.status == OK else None


def _fmt(field, value) -> str:
    if isinstance(value, list):
        return "/".join(str(v) for v in value)
    return f"{'DN' if field == 'dn' else 'PN' if field == 'pn' else ''}{value}"


def enrich_row(article: dict, family_values: dict | None = None) -> dict:
    """Name/description evidence via the shared DATANORM enrich, then
    the structured columns on top, conflicts flagged."""
    name = article["name"]
    base = enrich({"article_no": article["article_no"], "name": name,
                   "rabattgruppe": "", "warengruppe": "",
                   "dimensions": [],
                   "longtext_segments": ([article["description"]]
                                         if article.get("description")
                                         else [])}, {}, {})
    attributes = dict(base["attributes"])
    notes = []
    conflicts = 0
    for field in ("dn", "pn", "werkstoff", "anschluss"):
        value, note = _structured(field, article.get(field) or "")
        if note:
            notes.append(note)
        if value is None:
            continue
        from_name = attributes.get(field)
        if field == "dn" and _DN_RANGE_RE.search(name):
            conflicts += 1
            attributes.pop("dn", None)
            notes.append(f"DN-Konflikt: Spalte DN{value}, Bezeichnung nennt "
                         f"einen DN-Bereich")
            continue
        if from_name is not None and from_name != value:
            conflicts += 1
            attributes.pop(field, None)
            label = {"dn": "DN", "pn": "PN", "werkstoff": "Werkstoff",
                     "anschluss": "Anschluss"}[field]
            notes.append(f"{label}-Konflikt: Spalte {_fmt(field, value)}, "
                         f"Bezeichnung {_fmt(field, from_name)}")
            continue
        attributes[field] = value

    t_max, note = _t_max(article.get("t_max") or "")
    if note:
        notes.append(note)
    if t_max is not None:
        from_name = _name_t_max(name)
        if from_name is not None and from_name != t_max:
            conflicts += 1
            notes.append(f"T-max-Konflikt: Spalte {t_max} °C, Bezeichnung "
                         f"{from_name} °C")
        else:
            attributes["t_max_c"] = t_max

    accessory = is_accessory_name(name)
    column_family = (None if accessory else _family_from_column(
        article.get("family") or "", family_values or {}))
    family = base["family"]
    if family is not None and normalization.scan_family(name) is None:
        # enrich's last tier maps ARI product LINES ('check', 'safe',
        # 'strain') — manufacturer vocabulary that would turn a generic
        # 'Safety-Kupplung' into a Sicherheitsventil. Keyword evidence only.
        family = None
    if accessory:
        family = None
    elif column_family and family and column_family != family:
        conflicts += 1
        notes.append(f"Familien-Konflikt: Spalte {column_family}, "
                     f"Bezeichnung {family}")
        family = None
    elif column_family:
        family = column_family
    elif article.get("family") and not family:
        notes.append(f"Familie nicht zuordenbar: {article['family']}")

    # base description = the file's own description (enrich's long-text
    # tier); the notes make every flagged decision visible to the reviewer
    description = " · ".join(
        p for p in [base["description"], *notes] if p) or None
    return {"family": family, "attributes": attributes,
            "description": description, "conflicts": conflicts,
            "notes": notes}


def build_articles(rows: list[dict], mapping: dict) -> tuple[list, dict]:
    """Mapped, parsed articles + the counts the report and notes carry."""
    columns = mapping["columns"]
    decimal = mapping.get("decimal", ",")
    price_units = {str(k).strip(): v for k, v in
                   (mapping.get("price_units") or DEFAULT_PRICE_UNITS).items()}
    report = {"rows": len(rows), "skipped_incomplete": 0,
              "unpriced": 0, "bad_price": 0, "bad_cost": 0,
              "unknown_price_unit": 0, "duplicates_skipped": [],
              "duplicates_merged": 0}
    by_no: dict = {}
    order = []
    for row in rows:
        def get(field, _row=row):
            header = columns.get(field)
            return _cell(_row.get(header)) if header else ""

        def raw(field, _row=row):
            header = columns.get(field)
            return _row.get(header) if header else None

        article_no, name = get("article_no"), get("name")
        if not article_no or not name:
            report["skipped_incomplete"] += 1
            continue
        list_price = cost_price = None
        unit_key = get("price_unit")
        price_unit = price_units.get(unit_key)
        try:
            parsed = parse_number(raw("list_price"), decimal)
        except ValueError:
            parsed = None
            report["bad_price"] += 1
        if parsed is not None and parsed <= 0:
            report["bad_price"] += 1
            parsed = None
        if parsed is not None and price_unit is None:
            # never assume per-1 for a code we have not been told about
            report["unknown_price_unit"] += 1
            parsed = None
        if parsed is not None:
            list_price = (parsed / Decimal(str(price_unit))).quantize(
                CENT, ROUND_HALF_UP)
        try:
            cost = parse_number(raw("cost_price"), decimal)
        except ValueError:
            cost = None
            report["bad_cost"] += 1
        if cost is not None and cost <= 0:
            report["bad_cost"] += 1
            cost = None
        if cost is not None and price_unit is not None:
            cost_price = (cost / Decimal(str(price_unit))).quantize(
                CENT, ROUND_HALF_UP)
        article = {
            "article_no": article_no[:64], "name": name,
            "description": get("description") or None,
            "list_price": list_price, "cost_price": cost_price,
            "unit": get("unit")[:16] or None,
            "rabattgruppe": get("rabattgruppe")[:32] or None,
            "family": get("family"), "dn": get("dn"), "pn": get("pn"),
            "werkstoff": get("werkstoff"), "anschluss": get("anschluss"),
            "t_max": get("t_max"),
        }
        if article_no in by_no:
            if by_no[article_no] == article:
                report["duplicates_merged"] += 1
            elif article_no not in report["duplicates_skipped"]:
                report["duplicates_skipped"].append(article_no)
            continue
        by_no[article_no] = article
        order.append(article_no)
    skipped = set(report["duplicates_skipped"])
    articles = [by_no[n] for n in order if n not in skipped]
    report["unpriced"] = sum(1 for a in articles if a["list_price"] is None)
    return articles, report


def _retire_previous(session, source: str, activate: bool) -> None:
    """Idempotent re-import, the DATANORM importer's rule: drop previous
    batches of the same file that nothing references; keep referenced
    ones (their pins and quote provenance stay valid). The live batch
    is only switched off when the new one is ACTIVATED — an inactive
    trial import must never leave matching without a catalog."""
    for old in session.execute(select(CatalogImportBatch).where(
            CatalogImportBatch.source_filename == source)).scalars().all():
        if old.active and not activate:
            print(f"Batch {old.id} bleibt aktiv (Neuimport ohne "
                  f"--activate)")
            continue
        pinned = session.execute(select(func.count()).select_from(
            TenderPosition).where(
            TenderPosition.match_batch_id == old.id)).scalar_one()
        used = session.execute(select(func.count()).select_from(
            MatchCandidate).join(
            CatalogProduct,
            MatchCandidate.product_id == CatalogProduct.id).where(
            CatalogProduct.import_batch_id == old.id)).scalar_one()
        quoted = session.execute(select(func.count()).select_from(
            QuoteLine).join(
            CatalogProduct, QuoteLine.product_id == CatalogProduct.id).where(
            CatalogProduct.import_batch_id == old.id)).scalar_one()
        if pinned or used or quoted:
            print(f"Batch {old.id} bleibt erhalten: referenziert von "
                  f"{pinned} LV-Position(en), {used} Match-Kandidat(en), "
                  f"{quoted} Angebotszeile(n)")
            old.active = False
            continue
        session.execute(delete(CatalogProduct).where(
            CatalogProduct.import_batch_id == old.id))
        session.flush()
        session.delete(old)
    session.flush()


def batch_notes(label: str, report: dict, conflicts: int,
                enriched: dict, total: int) -> str:
    parts = [f"Importiert via scripts.import_catalog ({label})",
             f"{report['rows']} Zeilen, {total} Artikel"]
    if report["skipped_incomplete"]:
        parts.append(f"{report['skipped_incomplete']} Zeile(n) ohne "
                     f"Artikelnummer/Bezeichnung übersprungen")
    if report["unpriced"]:
        parts.append(f"{report['unpriced']} Artikel ohne Listenpreis")
    if report["unknown_price_unit"]:
        parts.append(f"{report['unknown_price_unit']} mit unbekannter "
                     f"Preiseinheit (nicht bepreist)")
    if report["bad_cost"]:
        parts.append(f"{report['bad_cost']} EK-Werte nicht lesbar")
    if conflicts:
        parts.append(f"{conflicts} Attribut-Konflikt(e) Spalte vs. "
                     f"Bezeichnung (kein Attribut geschrieben)")
    if report["duplicates_skipped"]:
        shown = ", ".join(report["duplicates_skipped"][:10])
        parts.append(f"WARNUNG: {len(report['duplicates_skipped'])} "
                     f"Artikelnummer(n) mit widersprüchlichen Zeilen "
                     f"übersprungen: {shown}")
    parts.append("Anreicherung: " + ", ".join(
        f"{k} {v}/{total}" for k, v in enriched.items()))
    return " — ".join(parts)


def run(path: pathlib.Path, mapping_path, activate: bool = False,
        dry_run: bool = False):
    from app.db import SessionLocal
    mapping = load_mapping(mapping_path)
    rows = read_table(path, mapping)
    articles, report = build_articles(rows, mapping)
    label = mapping.get("source_label") or path.name
    enriched_counts = {"family": 0, "dn": 0, "pn": 0, "werkstoff": 0,
                       "anschluss": 0}
    conflicts = 0
    products = []
    for article in articles:
        extra = enrich_row(article, mapping.get("family_values"))
        conflicts += extra["conflicts"]
        for key in ("dn", "pn", "werkstoff", "anschluss"):
            enriched_counts[key] += key in extra["attributes"]
        enriched_counts["family"] += extra["family"] is not None
        products.append((article, extra))
    notes = batch_notes(label, report, conflicts, enriched_counts,
                        len(articles))
    print(notes.replace(" — ", "\n"))
    if dry_run:
        print("Probelauf: nichts geschrieben")
        return None
    session = SessionLocal()
    try:
        source = f"{SOURCE_PREFIX}{path.name}"
        _retire_previous(session, source, activate)
        batch = CatalogImportBatch(source_filename=source[:255],
                                   row_count=len(articles),
                                   active=activate, notes=notes)
        session.add(batch)
        session.flush()
        for article, extra in products:
            session.add(CatalogProduct(
                import_batch_id=batch.id,
                article_no=article["article_no"],
                name=article["name"][:255],
                description=extra["description"],
                product_family=extra["family"],
                attributes=extra["attributes"],
                list_price=article["list_price"],
                cost_price=article["cost_price"],
                rabattgruppe=article["rabattgruppe"],
                unit=article["unit"]))
        session.commit()
        print(f"batch {batch.id} ({'ACTIVE' if activate else 'inactive'}): "
              f"{len(articles)} articles")
        return batch.id
    finally:
        session.close()


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("path", type=pathlib.Path,
                    help="ERP-Export (.csv oder .xlsx)")
    ap.add_argument("--mapping", required=True,
                    help="Spalten-Mapping (JSON), siehe "
                         "config/catalog_mapping.example.json")
    ap.add_argument("--activate", action="store_true",
                    help="neuen Batch aktivieren (Standard: inaktiv — der "
                         "gepinnte Batch bedient weiter das Matching)")
    ap.add_argument("--dry-run", action="store_true",
                    help="nur lesen und berichten, nichts schreiben")
    args = ap.parse_args()
    try:
        run(args.path, args.mapping, args.activate, args.dry_run)
    except MappingError as exc:
        raise SystemExit(f"Mapping-Fehler: {exc}") from exc
