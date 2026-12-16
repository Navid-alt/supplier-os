"""ERP handover file (brief M6/M14 V1: "CSV/XLSX to their import spec").

One row per inquiry POSITION of the chosen quote version, columns from a
JSON spec (config/erp_export.example.json; settings.erp_export_config),
German defaults: ';' delimiter, ',' decimals. A position the quote could
not price is exported with EMPTY price cells and the reason in the flag
column — the ERP operator sees the gap, nothing is invented (no article
number for an unconfirmed candidate, no quantity the customer never
named)."""

import csv
import io
import json
import pathlib
import unicodedata
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select

from app.config import settings
from app.models import CatalogProduct, Customer, Position, Quote, QuoteLine
from app.pricing import net_unit_price
from app.quoting import (
    CENT,
    VIENNA,
    best_candidate,
    excluded_candidates,
    fmt_qty,
    pricing_blocker,
    quote_number,
)

DEFAULT_SPEC = {
    "delimiter": ";",
    "decimal": ",",
    "encoding": "utf-8-sig",
    "columns": [
        {"header": "Angebotsnr", "field": "quote_no"},
        {"header": "Version", "field": "quote_version"},
        {"header": "Kundennr", "field": "customer_no"},
        {"header": "Pos", "field": "line_no"},
        {"header": "Artikelnummer", "field": "article_no"},
        {"header": "Bezeichnung", "field": "name"},
        {"header": "Menge", "field": "quantity"},
        {"header": "Einheit", "field": "unit"},
        {"header": "Einzelpreis netto", "field": "unit_price"},
        {"header": "Rabatt %", "field": "discount_pct"},
        {"header": "Gesamt netto", "field": "line_total"},
        {"header": "Hinweis", "field": "flag"},
    ],
}
# field -> kind; money/percent/quantity get the configured decimal mark
FIELDS = {
    "quote_no": "text", "quote_version": "int", "quote_date": "text",
    "customer_no": "text", "customer_name": "text", "line_no": "int",
    "article_no": "text", "name": "text", "quantity": "qty",
    "unit": "text", "unit_price": "money", "net_unit_price": "money",
    "discount_pct": "money", "line_total": "money", "currency": "text",
    "flag": "text",
}
# Spreadsheet formula injection: a catalog or customer text starting with
# one of these runs as a formula when a human opens the CSV in Excel
_FORMULA_START = ("=", "+", "-", "@", "\t", "\r")


class ExportSpecError(ValueError):
    pass


def load_spec(path: str | None = None) -> dict:
    """The configured spec merged over the defaults; validated so a typo
    fails loudly at export time instead of producing an empty column."""
    path = path if path is not None else settings.erp_export_config
    spec = json.loads(json.dumps(DEFAULT_SPEC))     # never mutate defaults
    if path:
        custom = json.loads(pathlib.Path(path).read_text(encoding="utf-8"))
        spec.update({k: v for k, v in custom.items()
                     if not k.startswith("_")})
    columns = spec.get("columns")
    if not isinstance(columns, list) or not columns:
        raise ExportSpecError("Export-Spezifikation ohne 'columns'")
    for column in columns:
        if not isinstance(column, dict) or column.get("field") not in FIELDS:
            raise ExportSpecError(
                f"Unbekanntes Exportfeld {column!r} (erlaubt: "
                f"{', '.join(sorted(FIELDS))})")
        column.setdefault("header", column["field"])
    if spec.get("decimal") not in (",", "."):
        raise ExportSpecError("'decimal' muss ',' oder '.' sein")
    if len(str(spec.get("delimiter", ";"))) != 1:
        raise ExportSpecError("'delimiter' muss genau ein Zeichen sein")
    encoding = str(spec.get("encoding", "utf-8-sig"))
    try:
        "".encode(encoding)     # also refuses non-text codecs (rot13)
    except LookupError as exc:
        raise ExportSpecError(f"Unbekannte Zeichenkodierung {encoding!r}") from exc
    # the configured parts of the file must be writable in its encoding
    # (row values are made so by to_csv; a header is never guessed)
    for text in [str(spec.get("delimiter", ";"))] + [
            str(c["header"]) for c in columns]:
        try:
            text.encode(encoding)
        except UnicodeEncodeError as exc:
            raise ExportSpecError(
                f"'{text}' ist in der Kodierung {encoding} nicht darstellbar") from exc
    return spec


def export_rows(session, inquiry, quote: Quote) -> list[dict]:
    """Typed values per position (Decimal / int / str / None)."""
    positions = session.execute(
        select(Position).where(Position.inquiry_id == inquiry.id)
        .order_by(Position.line_no)).scalars().all()
    lines = {line.position_id: line for line in session.execute(
        select(QuoteLine).where(QuoteLine.quote_id == quote.id)).scalars()}
    customer = (session.get(Customer, inquiry.customer_id)
                if inquiry.customer_id else None)
    common = {
        "quote_no": quote_number(inquiry),
        "quote_version": quote.version,
        "quote_date": (quote.sent_at or quote.created_at).astimezone(
            VIENNA).strftime("%d.%m.%Y"),
        "customer_no": (customer.erp_customer_no if customer else None),
        "customer_name": customer.name if customer else None,
        "currency": quote.currency or "EUR",
    }
    rows = []
    for position in positions:
        line = lines.get(position.id)
        row = {**common, "line_no": position.line_no}
        if line is not None:
            product = session.get(CatalogProduct, line.product_id)
            net_unit = net_unit_price(line.unit_price, line.discount_pct)
            chosen = ((line.applied_rules or {}).get("match") or {}).get(
                "chosen", True)
            row.update({
                "article_no": product.article_no if product else None,
                "name": product.name if product else None,
                "quantity": line.quantity,
                "unit": position.unit or (product.unit if product else None)
                        or "Stk",
                "unit_price": line.unit_price,
                "net_unit_price": net_unit,
                "discount_pct": line.discount_pct,
                "line_total": line.line_total,
                "flag": (None if chosen else
                         "Zuordnung nicht bestätigt (Vorschlag)"),
            })
        else:
            best = (best_candidate(session, position.id)
                    if position.quantity is not None else None)
            product = (session.get(CatalogProduct, best.product_id)
                       if best is not None else None)
            blocker = pricing_blocker(
                position, best, product,
                excluded_candidates(session, position.id)
                if best is None and position.quantity is not None else 0)
            reason = (blocker["note"].split(" — ")[0] if blocker
                      else "kein Katalogtreffer")
            row.update({
                "article_no": None,
                # the customer's own words, on ONE line: a multi-line
                # quoted cell breaks many ERP CSV importers
                "name": " ".join((position.free_text or "").split())[:255]
                        or None,
                "quantity": position.quantity,
                "unit": position.unit,
                "unit_price": None, "net_unit_price": None,
                "discount_pct": None, "line_total": None,
                "flag": f"NICHT BEPREIST: {reason}",
            })
        rows.append(row)
    return rows


def _text(value) -> str:
    text = "" if value is None else str(value)
    if text.startswith(_FORMULA_START):
        text = "'" + text
    return text


def _format(value, kind: str, decimal: str) -> str:
    if value is None:
        return ""
    if kind == "money":
        return format(Decimal(value).quantize(CENT, ROUND_HALF_UP),
                      "f").replace(".", decimal)
    if kind == "qty":
        return fmt_qty(value).replace(".", decimal)
    if kind == "int":
        return str(value)
    return _text(value)


# a character the configured legacy encoding lacks, spelled with ones it
# has — the meaning stays ('Temperatur ≤ 120 °C' -> '<= 120 °C')
_SPELLED = {"≤": "<=", "≥": ">=", "≠": "!=", "→": "->", "←": "<-",
            "–": "-", "—": "-", "‒": "-", "−": "-", "‚": ",", "„": '"',
            "“": '"', "”": '"', "‘": "'", "’": "'", "′": "'", "″": '"',
            "…": "...", "€": "EUR", "×": "x", "±": "+/-", "⌀": "DN",
            "ä": "ae", "ö": "oe", "ü": "ue", "Ä": "Ae", "Ö": "Oe",
            "Ü": "Ue", "ß": "ss", "°": " Grad", " ": " ",
            " ": " "}
REPLACED_NOTE = "Sonderzeichen ersetzt"


def _encodable(text: str, encoding: str) -> tuple[str, bool]:
    """(text writable in `encoding`, whether anything had to be spelled
    differently). A missing character becomes its known spelling, else
    its base letter without the accent (č -> c), else '?'."""
    try:
        text.encode(encoding)
        return text, False
    except UnicodeEncodeError:
        pass
    out = []
    for char in text:
        options = (char, _SPELLED.get(char),
                   "".join(c for c in unicodedata.normalize("NFKD", char)
                           if not unicodedata.combining(c)))
        for option in options:
            if not option:
                continue
            try:
                option.encode(encoding)
            except UnicodeEncodeError:
                continue
            out.append(option)
            break
        else:
            out.append("?")
    return "".join(out), True


def to_csv(rows: list[dict], spec: dict) -> bytes:
    """A legacy encoding (cp1252 / ISO-8859-1 for older ERP importers)
    cannot hold every character a customer types: such a cell is spelled
    with characters it has and the row's flag says so. The export used to
    die with a 500 on the first '≤' in an unpriced position's free text."""
    encoding = str(spec.get("encoding", "utf-8-sig"))
    flag_index = next((i for i, c in enumerate(spec["columns"])
                       if c["field"] == "flag"), None)
    buffer = io.StringIO()
    writer = csv.writer(buffer, delimiter=spec.get("delimiter", ";"),
                        lineterminator="\r\n")
    writer.writerow([c["header"] for c in spec["columns"]])
    for row in rows:
        cells, replaced = [], False
        for column in spec["columns"]:
            value = row.get(column["field"])
            kind = FIELDS[column["field"]]
            if kind == "text" and value is not None:
                # spelled BEFORE the formula guard: '−5' becomes '-5'
                text, changed = _encodable(str(value), encoding)
                cells.append(_text(text))
                replaced = replaced or changed
            else:
                cells.append(_format(value, kind, spec["decimal"]))
        if replaced and flag_index is not None:
            flag = cells[flag_index]
            cells[flag_index] = (f"{flag} | {REPLACED_NOTE}" if flag
                                 else REPLACED_NOTE)
        writer.writerow(cells)
    return buffer.getvalue().encode(encoding)


def to_xlsx(rows: list[dict], spec: dict) -> bytes:
    """Native numbers (Decimal cells) — the decimal mark is the viewer's
    locale's business in a workbook, never a string."""
    import openpyxl
    from openpyxl.styles import Font
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Angebot"
    sheet.append([c["header"] for c in spec["columns"]])
    for cell in sheet[1]:
        cell.font = Font(bold=True)
    for row in rows:
        values = []
        for column in spec["columns"]:
            kind = FIELDS[column["field"]]
            value = row.get(column["field"])
            if value is None:
                values.append(None)
            elif kind in ("money", "qty"):
                values.append(Decimal(value))
            elif kind == "int":
                values.append(int(value))
            else:
                values.append(_text(value))
        sheet.append(values)
    for index, column in enumerate(spec["columns"], start=1):
        kind = FIELDS[column["field"]]
        if kind in ("money", "qty"):
            for (cell,) in sheet.iter_rows(min_row=2, min_col=index,
                                           max_col=index):
                cell.number_format = "#,##0.00" if kind == "money" \
                    else "#,##0.###"
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def export_filename(inquiry, quote: Quote, suffix: str) -> str:
    return f"{quote_number(inquiry)}_v{quote.version}.{suffix}"
