"""Shadow operation comparison (pilot playbook weeks 2-3).

The system drafts while the staff keep their old process; SHADOW_MODE
forces the mail sink, so nothing the system writes reaches a customer.
Afterwards the quotes the staff ACTUALLY sent are imported from their
export and compared with the system's drafts:

  import_file(session, path, mapping)   one CSV/XLSX export -> INSERT-only
      shadow_quote_line rows (columns: inquiry reference OR customer +
      inquiry date, article_no, quantity, unit_price, sent_at). Rows
      that do not parse are reported with their row number, never
      guessed; a number carrying both '.' and ',' reads the LAST one as
      the decimal mark ('1.234,50' and '1,234.50'). Re-importing the
      same file is refused (sha256).
  build_report(session, date_from, date_to)   per inquiry and in
      aggregate: same article chosen, quantity equal, unit price
      deviation %, lines only on one side, time-to-quote human vs system
      — and every reference that could not be matched to an inquiry,
      with the reason. Nothing is matched by similarity: a reference is
      an inquiry id (or its first 8+ characters), the Message-ID of the
      customer's mail, or customer + inquiry date when that names
      exactly ONE inquiry.

Definitions (printed with the report):
  - system price = the draft's NET unit price (list price less the
    applied discount), compared with the staff's unit price;
    deviation % = (system - human) / human.
  - lines pair by article number (trimmed, case- and blank-insensitive);
    a different article is one 'nur Mensch' plus one 'nur System' line.
  - time-to-quote starts at the inquiry's arrival (inquiry.created_at);
    system = its draft reaching 'in_review', human = the export's
    sent_at (whole days when the export has dates only).
"""

import csv
import hashlib
import io
import re
import statistics
import uuid
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy import String, cast, func, select

from app.models import (
    CatalogProduct,
    Customer,
    InboundMessage,
    Inquiry,
    InquiryEvent,
    OutboundMessage,
    Position,
    Quote,
    QuoteLine,
    ShadowQuoteLine,
)
from app.time_utils import VIENNA

CENT = Decimal("0.01")
FIELDS = ("inquiry_ref", "customer_ref", "inquiry_date", "article_no",
          "quantity", "unit_price", "sent_at")
REQUIRED = ("article_no", "quantity", "unit_price", "sent_at")
# folded header names each field is recognised by (see _fold)
ALIASES = {
    "inquiry_ref": ("inquiry_ref", "inquiry", "inquiry_id", "anfrage",
                    "anfrage_id", "anfragenr", "anfrage_nr", "vorgang",
                    "vorgangsnr", "vorgang_nr", "referenz", "reference",
                    "ref", "message_id"),
    "customer_ref": ("customer", "customer_ref", "customer_no", "kunde",
                     "kundennr", "kunden_nr", "kundennummer"),
    "inquiry_date": ("date", "datum", "inquiry_date", "anfragedatum",
                     "anfrage_datum", "eingang", "eingangsdatum"),
    "article_no": ("article_no", "article", "artikel", "artikelnr",
                   "artikel_nr", "artikelnummer", "art_nr", "sku"),
    "quantity": ("quantity", "qty", "menge", "anzahl"),
    "unit_price": ("unit_price", "price", "preis", "einzelpreis", "ep",
                   "netto_ep", "stueckpreis"),
    "sent_at": ("sent_at", "sent", "versendet", "versendet_am",
                "gesendet", "versanddatum", "angebotsdatum",
                "angebot_datum"),
}
MAX_LEN = {"inquiry_ref": 255, "customer_ref": 255, "article_no": 64}


class ShadowImportError(Exception):
    """The file as a whole cannot be imported (format, columns, twice)."""


# ------------------------------------------------------------ parsing

_UMLAUTS = str.maketrans({"ä": "ae", "ö": "oe", "ü": "ue", "ß": "ss"})


def _fold(header) -> str:
    text = str(header or "").strip().lower().translate(_UMLAUTS)
    return re.sub(r"_+", "_", re.sub(r"[^a-z0-9]", "_", text)).strip("_")


def parse_mapping(spec: str | None) -> dict[str, str]:
    """'article_no=Art.-Nr.,unit_price=EP' -> {field: header}."""
    mapping = {}
    for part in (spec or "").split(","):
        if not part.strip():
            continue
        if "=" not in part:
            raise ShadowImportError(f"Zuordnung {part!r}: erwartet "
                                    f"feld=Spaltenname")
        name, header = (s.strip() for s in part.split("=", 1))
        if name not in FIELDS:
            raise ShadowImportError(
                f"unbekanntes Feld {name!r} — erlaubt: {', '.join(FIELDS)}")
        mapping[name] = header
    return mapping


def resolve_columns(header: list, mapping: dict[str, str] | None = None
                    ) -> dict[str, int]:
    folded = [_fold(h) for h in header]
    columns: dict[str, int] = {}
    for name, wanted in (mapping or {}).items():
        target = _fold(wanted)
        if target not in folded:
            raise ShadowImportError(
                f"Spalte {wanted!r} (für {name}) nicht in der Kopfzeile: "
                f"{[str(h) for h in header if h is not None]}")
        columns[name] = folded.index(target)
    for name in FIELDS:
        if name in columns:
            continue
        for index, value in enumerate(folded):
            if value in ALIASES[name] and index not in columns.values():
                columns[name] = index
                break
    return columns


class _Semicolon(csv.excel):
    delimiter = ";"


def read_table(path: Path, sheet: str | None = None
               ) -> list[tuple[int, list]]:
    """(1-based row number, cells) for every non-empty row."""
    suffix = path.suffix.lower()
    if suffix in (".xlsx", ".xlsm"):
        import openpyxl
        book = openpyxl.load_workbook(path, read_only=True, data_only=True)
        try:
            if sheet and sheet not in book.sheetnames:
                raise ShadowImportError(f"Blatt {sheet!r} fehlt")
            ws = book[sheet] if sheet else book.worksheets[0]
            rows = [list(r) for r in ws.iter_rows(values_only=True)]
        finally:
            book.close()
    elif suffix in (".csv", ".txt"):
        raw = path.read_bytes()
        try:
            text = raw.decode("utf-8-sig")
        except UnicodeDecodeError:
            text = raw.decode("cp1252")
        # delimiter from the HEADER line: data rows carry decimal commas
        # ("12,50"), which a sniffer over the body can take for the
        # separator; a German Excel export defaults to ';'
        header_line = next((line for line in text.splitlines()
                            if line.strip()), "")
        counts = {d: header_line.count(d) for d in (";", "\t", ",", "|")}
        delimiter = max(counts, key=lambda d: counts[d])
        dialect = _Semicolon
        if counts[delimiter] and delimiter != ";":
            dialect = type("_Sniffed", (csv.excel,),
                           {"delimiter": delimiter})
        rows = [list(r) for r in csv.reader(io.StringIO(text), dialect)]
    else:
        raise ShadowImportError(f"{path.name}: nur .csv oder .xlsx")
    return [(i, row) for i, row in enumerate(rows, start=1)
            if any(str(c).strip() for c in row if c is not None)]


def _text(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)                    # 4711.0 -> "4711"
    text = " ".join(str(value).split())
    return text or None


def _decimal(value, what: str) -> Decimal:
    if isinstance(value, bool):
        raise ValueError(f"{what}: kein Zahlwert")
    if isinstance(value, (int, float, Decimal)):
        return Decimal(str(value))
    text = str(value or "").replace(" ", " ").strip()
    text = re.sub(r"(?i)\s*(€|eur)\s*", "", text)
    match = re.fullmatch(r"([+-]?[\d.,' ]*\d)\s*[a-zäöü.]*", text, re.I)
    if not match:
        raise ValueError(f"{what}: {value!r} ist keine Zahl")
    number = match.group(1).replace(" ", "").replace("'", "")
    if "," in number and "." in number:
        # both marks: the LAST one is the decimal separator and the other
        # must group thousands ('1.234,50' / '1,234.50'). Treating every
        # comma as German read an English '1,234.50' as 1.2345 — a valid
        # number, so the row imported silently 1000x off. Any other mix
        # is reported, never guessed.
        if re.fullmatch(r"[+-]?\d{1,3}(\.\d{3})+,\d+", number):
            number = number.replace(".", "").replace(",", ".")
        elif re.fullmatch(r"[+-]?\d{1,3}(,\d{3})+\.\d+", number):
            number = number.replace(",", "")
        else:
            raise ValueError(f"{what}: {value!r} — Tausender- und "
                             f"Dezimaltrennzeichen nicht eindeutig")
    elif "," in number:
        number = number.replace(",", ".")
    elif re.fullmatch(r"[+-]?\d{1,3}(\.\d{3})+", number):
        number = number.replace(".", "")
    try:
        return Decimal(number)
    except InvalidOperation:
        raise ValueError(f"{what}: {value!r} ist keine Zahl") from None


_DATE_FORMATS = ("%d.%m.%Y", "%d.%m.%y")
_DATETIME_FORMATS = ("%d.%m.%Y %H:%M", "%d.%m.%Y %H:%M:%S",
                     "%d.%m.%y %H:%M")


def _date(value, what: str) -> date:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value or "").strip()
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).replace(tzinfo=VIENNA).date()
        except ValueError:
            continue
    raise ValueError(f"{what}: {value!r} ist kein Datum")


def _sent_at(value) -> tuple[datetime, str]:
    """(aware datetime, precision). Naive = Europe/Vienna; a bare date
    (or a spreadsheet date at exactly midnight) = precision 'day'."""
    if isinstance(value, datetime):
        moment = value
        precision = ("day" if moment.time() == time(0) and moment.tzinfo
                     is None else "minute")
    elif isinstance(value, date):
        moment, precision = datetime.combine(value, time(0)), "day"
    else:
        text = str(value or "").strip()
        if not text:
            raise ValueError("sent_at: leer")
        moment = None
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            moment, precision = datetime.fromisoformat(text), "day"
        else:
            try:
                moment, precision = datetime.fromisoformat(text), "minute"
            except ValueError:
                for fmt in _DATETIME_FORMATS:
                    try:
                        moment = datetime.strptime(text, fmt).replace(
                            tzinfo=VIENNA
                        )
                        precision = "minute"
                        break
                    except ValueError:
                        continue
                if moment is None:
                    for fmt in _DATE_FORMATS:
                        try:
                            moment = datetime.strptime(text, fmt).replace(
                                tzinfo=VIENNA
                            )
                            precision = "day"
                            break
                        except ValueError:
                            continue
        if moment is None:
            raise ValueError(f"sent_at: {value!r} ist kein Zeitpunkt")
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=VIENNA)
    return moment.astimezone(timezone.utc), precision


# ------------------------------------------------------------ import

@dataclass
class ImportResult:
    import_run: uuid.UUID
    filename: str
    imported: int = 0
    rejected: list[tuple[int, str]] = field(default_factory=list)
    columns: dict[str, str] = field(default_factory=dict)


def _row_values(cells: list, columns: dict[str, int]) -> dict:
    return {name: (cells[index] if index < len(cells) else None)
            for name, index in columns.items()}


def _parse_row(values: dict) -> dict:
    parsed = {}
    for name in ("inquiry_ref", "customer_ref", "article_no"):
        text = _text(values.get(name))
        if text is not None and len(text) > MAX_LEN[name]:
            raise ValueError(f"{name}: länger als {MAX_LEN[name]} Zeichen")
        parsed[name] = text
    if not parsed["article_no"]:
        raise ValueError("article_no: leer")
    quantity = _decimal(values.get("quantity"), "quantity")
    if quantity <= 0:
        raise ValueError(f"quantity: {quantity} ist nicht positiv")
    price = _decimal(values.get("unit_price"), "unit_price")
    if price < 0:
        raise ValueError(f"unit_price: {price} ist negativ")
    parsed["quantity"], parsed["unit_price"] = quantity, price
    raw_date = values.get("inquiry_date")
    parsed["inquiry_date"] = (_date(raw_date, "inquiry_date")
                              if _text(raw_date) else None)
    parsed["sent_at"], parsed["precision"] = _sent_at(values.get("sent_at"))
    return parsed


def import_file(session, path: Path, mapping: dict[str, str] | None = None,
                *, force: bool = False, sheet: str | None = None
                ) -> ImportResult:
    """One export file -> shadow_quote_line rows (caller commits)."""
    path = Path(path)
    payload = path.read_bytes()
    digest = hashlib.sha256(payload).hexdigest()
    if not force:
        earlier = session.execute(
            select(ShadowQuoteLine.import_run, ShadowQuoteLine.created_at)
            .where(ShadowQuoteLine.source_sha256 == digest).limit(1)).first()
        if earlier is not None:
            raise ShadowImportError(
                f"{path.name} wurde bereits importiert (Lauf "
                f"{earlier.import_run}, {earlier.created_at:%d.%m.%Y}) — "
                f"--force importiert es erneut")
    rows = read_table(path, sheet)
    if not rows:
        raise ShadowImportError(f"{path.name}: keine Zeilen")
    (_, header), body = rows[0], rows[1:]
    columns = resolve_columns(header, mapping)
    missing = [name for name in REQUIRED if name not in columns]
    if missing:
        raise ShadowImportError(
            f"Spalten fehlen: {', '.join(missing)} — Kopfzeile "
            f"{[str(h) for h in header if h is not None]}; mit --mapping "
            f"zuordnen (z. B. article_no=Artikel)")
    if "inquiry_ref" not in columns and not (
            "customer_ref" in columns and "inquiry_date" in columns):
        raise ShadowImportError(
            "keine Referenzspalte: inquiry_ref, oder customer_ref UND "
            "inquiry_date")
    result = ImportResult(uuid.uuid4(), path.name[:255], columns={
        name: str(header[index]) for name, index in columns.items()})
    for row_no, cells in body:
        try:
            parsed = _parse_row(_row_values(cells, columns))
        except ValueError as exc:
            result.rejected.append((row_no, str(exc)))
            continue
        session.add(ShadowQuoteLine(
            import_run=result.import_run, source_filename=result.filename,
            source_sha256=digest, row_no=row_no,
            inquiry_ref=parsed["inquiry_ref"],
            customer_ref=parsed["customer_ref"],
            inquiry_date=parsed["inquiry_date"],
            article_no=parsed["article_no"], quantity=parsed["quantity"],
            unit_price=parsed["unit_price"], sent_at=parsed["sent_at"],
            sent_at_precision=parsed["precision"]))
        result.imported += 1
    session.flush()
    return result


# ------------------------------------------------------------ resolution

_UUID_RE = re.compile(r"^[0-9a-f]{8}-?[0-9a-f]{4}-?[0-9a-f]{4}-?"
                      r"[0-9a-f]{4}-?[0-9a-f]{12}$", re.I)
_PREFIX_RE = re.compile(r"^[0-9a-f][0-9a-f-]{7,34}$", re.I)


def _day_bounds(day: date) -> tuple[datetime, datetime]:
    start = datetime.combine(day, time(0), tzinfo=VIENNA)
    return (start.astimezone(timezone.utc),
            (start + timedelta(days=1)).astimezone(timezone.utc))


def _resolve_ref(session, ref: str):
    if _UUID_RE.match(ref):
        inquiry_id = uuid.UUID(ref)
        if session.get(Inquiry, inquiry_id) is not None:
            return inquiry_id, None
        return None, f"Anfrage {ref} unbekannt"
    if "@" in ref:
        wanted = ref if ref.startswith("<") else f"<{ref}>"
        for model in (InboundMessage, OutboundMessage):
            hit = session.execute(
                select(model.inquiry_id)
                .where(model.message_id_header.in_((ref, wanted)),
                       model.inquiry_id.is_not(None)).limit(1)
            ).scalars().first()
            if hit is not None:
                return hit, None
        return None, f"Message-ID {ref} unbekannt"
    if _PREFIX_RE.match(ref):
        hits = session.execute(
            select(Inquiry.id)
            .where(cast(Inquiry.id, String).like(f"{ref.lower()}%"))
            .limit(3)).scalars().all()
        if len(hits) == 1:
            return hits[0], None
        if hits:
            return None, f"Referenz {ref} mehrdeutig ({len(hits)}+ Anfragen)"
        return None, f"Anfrage {ref} unbekannt"
    return None, (f"Referenz {ref!r} nicht erkannt (Anfrage-ID, deren "
                  f"Anfang oder Message-ID erwartet)")


def _resolve_customer_date(session, customer_ref: str, day: date):
    start, end = _day_bounds(day)
    query = select(Inquiry.id).where(Inquiry.created_at >= start,
                                     Inquiry.created_at < end)
    if "@" in customer_ref:
        query = query.where(func.lower(Inquiry.sender_email)
                            == customer_ref.lower())
    else:
        customers = session.execute(
            select(Customer.id).where(
                (Customer.erp_customer_no == customer_ref)
                | (func.lower(Customer.name) == customer_ref.lower()))
        ).scalars().all()
        if not customers:
            return None, f"Kunde {customer_ref!r} unbekannt"
        query = query.where(Inquiry.customer_id.in_(customers))
    hits = session.execute(query.limit(3)).scalars().all()
    if len(hits) == 1:
        return hits[0], None
    if hits:
        return None, (f"mehrdeutig: {len(hits)}+ Anfragen von "
                      f"{customer_ref} am {day:%d.%m.%Y}")
    return None, f"keine Anfrage von {customer_ref} am {day:%d.%m.%Y}"


def resolve(session, line: ShadowQuoteLine):
    """(inquiry_id, None) or (None, German reason)."""
    if line.inquiry_ref:
        return _resolve_ref(session, line.inquiry_ref.strip())
    if line.customer_ref and line.inquiry_date:
        return _resolve_customer_date(session, line.customer_ref.strip(),
                                      line.inquiry_date)
    return None, "keine Referenz (weder Anfrage noch Kunde + Datum)"


def reference_label(line: ShadowQuoteLine) -> str:
    if line.inquiry_ref:
        return line.inquiry_ref
    if line.customer_ref or line.inquiry_date:
        day = (f"{line.inquiry_date:%d.%m.%Y}" if line.inquiry_date
               else "ohne Datum")
        return f"{line.customer_ref or 'ohne Kunde'} / {day}"
    return "(ohne Referenz)"


# ------------------------------------------------------------ report

def norm_article(article_no: str | None) -> str | None:
    if article_no is None:
        return None
    return re.sub(r"\s+", "", article_no).casefold() or None


def _dedupe(lines: list[ShadowQuoteLine]) -> list[ShadowQuoteLine]:
    """Identical lines from DIFFERENT imports (overlapping exports) count
    once; repeats within one import are real (two identical lines)."""
    def key(line):
        return (line.inquiry_ref, line.customer_ref, line.inquiry_date,
                norm_article(line.article_no), line.quantity.normalize(),
                line.unit_price.normalize(), line.sent_at)
    per_run = Counter((line.import_run, key(line)) for line in lines)
    wanted: dict = {}
    for (_, k), count in per_run.items():
        wanted[k] = max(wanted.get(k, 0), count)
    out, taken = [], Counter()
    for line in sorted(lines, key=lambda ln: (ln.created_at, ln.row_no)):
        k = key(line)
        if taken[k] < wanted[k]:
            taken[k] += 1
            out.append(line)
    return out


def _net_unit(line: QuoteLine) -> Decimal:
    discount = Decimal(line.discount_pct or 0)
    return (line.unit_price * (1 - discount / 100)).quantize(
        CENT, ROUND_HALF_UP)


def _system_lines(session, inquiry_id):
    quote = session.execute(
        select(Quote).where(Quote.inquiry_id == inquiry_id)
        .order_by(Quote.version.desc())).scalars().first()
    if quote is None:
        return None, []
    rows = session.execute(
        select(QuoteLine, CatalogProduct.article_no)
        .outerjoin(CatalogProduct, CatalogProduct.id == QuoteLine.product_id)
        .where(QuoteLine.quote_id == quote.id)).all()
    return quote, [{"article_no": article, "quantity": line.quantity,
                    "net_price": _net_unit(line)}
                   for line, article in rows]


def _hours(delta: timedelta) -> float:
    return round(delta.total_seconds() / 3600, 2)


def _pct(part, whole) -> float | None:
    return round(100 * part / whole, 1) if whole else None


def _compare_inquiry(session, inquiry: Inquiry, human: list) -> dict:
    quote, system = _system_lines(session, inquiry.id)
    by_article_h = defaultdict(list)
    by_article_s = defaultdict(list)
    for line in human:
        by_article_h[norm_article(line.article_no)].append(line)
    for line in system:
        by_article_s[norm_article(line["article_no"])].append(line)
    rows = []
    for article in sorted(set(by_article_h) | set(by_article_s),
                          key=lambda a: a or ""):
        hs = sorted(by_article_h.get(article, []), key=lambda ln: ln.quantity)
        ss = sorted(by_article_s.get(article, []) if article else [],
                    key=lambda ln: ln["quantity"])
        for index in range(max(len(hs), len(ss))):
            h = hs[index] if index < len(hs) else None
            s = ss[index] if index < len(ss) else None
            row = {"article_no": (h.article_no if h is not None
                                  else s["article_no"]) or "—",
                   "side": ("beide" if h is not None and s is not None
                            else "nur Mensch" if h is not None
                            else "nur System"),
                   "human_qty": h.quantity if h is not None else None,
                   "system_qty": s["quantity"] if s is not None else None,
                   "human_price": h.unit_price if h is not None else None,
                   "system_price": s["net_price"] if s is not None else None,
                   "qty_equal": None, "price_dev_pct": None}
            if h is not None and s is not None:
                row["qty_equal"] = (h.quantity.normalize()
                                    == Decimal(s["quantity"]).normalize())
                if h.unit_price > 0:
                    row["price_dev_pct"] = round(float(
                        (s["net_price"] - h.unit_price) / h.unit_price
                        * 100), 2)
            rows.append(row)
    # system lines without an article (no product chosen) never pair
    rows.extend(
        {"article_no": "—", "side": "nur System",
         "human_qty": None, "system_qty": s["quantity"],
         "human_price": None, "system_price": s["net_price"],
         "qty_equal": None, "price_dev_pct": None}
        for s in by_article_s.get(None, [])
    )

    both = [r for r in rows if r["side"] == "beide"]
    deviations = [r["price_dev_pct"] for r in both
                  if r["price_dev_pct"] is not None]
    precise = [ln.sent_at for ln in human if ln.sent_at_precision == "minute"]
    human_hours = human_days = None
    if precise:
        human_hours = _hours(min(precise) - inquiry.created_at)
    else:
        first_day = min(ln.sent_at for ln in human).astimezone(VIENNA).date()
        human_days = (first_day
                      - inquiry.created_at.astimezone(VIENNA).date()).days
    in_review = session.execute(
        select(func.min(InquiryEvent.created_at))
        .where(InquiryEvent.inquiry_id == inquiry.id,
               InquiryEvent.to_state == "in_review")).scalar()
    positions = session.execute(
        select(func.count()).select_from(Position)
        .where(Position.inquiry_id == inquiry.id)).scalar_one()
    return {
        "inquiry_id": str(inquiry.id),
        "reference": ", ".join(sorted({reference_label(ln) for ln in human})),
        "customer": inquiry.sender_email,
        "status": inquiry.status,
        "quote_version": quote.version if quote is not None else None,
        "positions": positions,
        "human_lines": len(human),
        "system_lines": len(system),
        "same_article": len(both),
        "human_only": sum(r["side"] == "nur Mensch" for r in rows),
        "system_only": sum(r["side"] == "nur System" for r in rows),
        "qty_equal": sum(bool(r["qty_equal"]) for r in both),
        "price_dev_abs_mean_pct": (round(statistics.fmean(
            abs(d) for d in deviations), 2) if deviations else None),
        "human_hours": human_hours,
        "human_days": human_days,
        "system_hours": (_hours(in_review - inquiry.created_at)
                         if in_review is not None else None),
        "lines": rows,
    }


def _median(values):
    values = [v for v in values if v is not None]
    return round(statistics.median(values), 2) if values else None


def build_report(session, date_from: date | None = None,
                 date_to: date | None = None) -> dict:
    lines = session.execute(select(ShadowQuoteLine)).scalars().all()

    def in_period(moment: datetime) -> bool:
        day = moment.astimezone(VIENNA).date()
        return ((date_from is None or day >= date_from)
                and (date_to is None or day <= date_to))

    lines = _dedupe([ln for ln in lines if in_period(ln.sent_at)])
    groups: dict = defaultdict(list)
    unresolved: dict = defaultdict(list)
    cache: dict = {}
    for line in lines:
        key = (line.inquiry_ref, line.customer_ref, line.inquiry_date)
        if key not in cache:
            cache[key] = resolve(session, line)
        inquiry_id, reason = cache[key]
        if inquiry_id is None:
            unresolved[(reference_label(line), reason)].append(line)
        else:
            groups[inquiry_id].append(line)

    inquiries = []
    for inquiry_id, human in groups.items():
        inquiry = session.get(Inquiry, inquiry_id)
        inquiries.append(_compare_inquiry(session, inquiry, human))
    inquiries.sort(key=lambda r: r["reference"])

    # drafts the staff have no counterpart for (in the same period)
    start = (_day_bounds(date_from)[0] if date_from else None)
    end = (_day_bounds(date_to)[1] if date_to else None)
    query = (select(Inquiry.id).join(Quote, Quote.inquiry_id == Inquiry.id)
             .distinct())
    if start is not None:
        query = query.where(Inquiry.created_at >= start)
    if end is not None:
        query = query.where(Inquiry.created_at < end)
    system_only = sorted(str(i) for i in session.execute(query).scalars()
                         if i not in groups)

    resolved_lines = sum(r["human_lines"] for r in inquiries)
    same = sum(r["same_article"] for r in inquiries)
    deviations = [row["price_dev_pct"] for r in inquiries
                  for row in r["lines"] if row["price_dev_pct"] is not None]
    return {
        "period": {"from": date_from.isoformat() if date_from else None,
                   "to": date_to.isoformat() if date_to else None},
        "inquiries_compared": len(inquiries),
        "human_lines": len(lines),
        "resolved_lines": resolved_lines,
        "unresolved_lines": sum(len(v) for v in unresolved.values()),
        "same_article": same,
        "same_article_pct": _pct(same, resolved_lines),
        "qty_equal": sum(r["qty_equal"] for r in inquiries),
        "qty_equal_pct": _pct(sum(r["qty_equal"] for r in inquiries), same),
        "price_dev_abs_mean_pct": (round(statistics.fmean(
            abs(d) for d in deviations), 2) if deviations else None),
        "price_dev_median_pct": _median(deviations),
        "price_dev_max_abs_pct": (round(max(abs(d) for d in deviations), 2)
                                  if deviations else None),
        "human_only_lines": sum(r["human_only"] for r in inquiries),
        "system_only_lines": sum(r["system_only"] for r in inquiries),
        "human_hours_median": _median(r["human_hours"] for r in inquiries),
        "human_days_median": _median(r["human_days"] for r in inquiries),
        "system_hours_median": _median(r["system_hours"]
                                       for r in inquiries),
        "system_only_inquiries": system_only,
        "unresolved": [{"reference": ref, "reason": reason,
                        "lines": len(group),
                        "rows": sorted(f"{ln.source_filename}:{ln.row_no}"
                                       for ln in group)}
                       for (ref, reason), group in sorted(
                           unresolved.items(), key=lambda kv: kv[0][0])],
        "inquiries": inquiries,
    }


# ------------------------------------------------------------ output

DEFINITIONS = (
    "Systempreis = Netto-Einzelpreis des Entwurfs (Listenpreis abzüglich "
    "Rabatt); Abweichung % = (System − Mensch) / Mensch.",
    "Positionen werden über die Artikelnummer gepaart (ohne Leerzeichen, "
    "Groß/Klein egal); ein anderer Artikel zählt als je eine Zeile "
    "'nur Mensch' und 'nur System'.",
    "Zeit bis Angebot ab Eingang der Anfrage: System = Entwurf in Prüfung, "
    "Mensch = versendet laut Export (ganze Tage, wenn der Export nur "
    "Datumsangaben hat).",
    "Nicht zugeordnete Referenzen werden nie geraten — sie stehen mit "
    "Grund in der Liste.",
)


def _num(value, suffix="") -> str:
    if value is None:
        return "—"
    text = (f"{value:,.2f}" if isinstance(value, (float, Decimal))
            else f"{value:,}")
    return text.replace(",", "X").replace(".", ",").replace("X", ".") \
        + suffix


def format_text(report: dict) -> str:
    period = report["period"]
    out = ["Schattenbetrieb — Vergleich Mensch vs. System",
           f"Zeitraum: {period['from'] or 'Anfang'} bis "
           f"{period['to'] or 'heute'}", ""]
    out += [
        f"Anfragen verglichen:        {report['inquiries_compared']}",
        f"Zeilen (Mensch):            {report['human_lines']} "
        f"(zugeordnet {report['resolved_lines']}, nicht zugeordnet "
        f"{report['unresolved_lines']})",
        f"Gleicher Artikel:           {report['same_article']} "
        f"({_num(report['same_article_pct'], ' %')})",
        f"Menge gleich:               {report['qty_equal']} "
        f"({_num(report['qty_equal_pct'], ' %')} der gleichen Artikel)",
        f"Preisabweichung |Ø|:        "
        f"{_num(report['price_dev_abs_mean_pct'], ' %')} "
        f"(Median {_num(report['price_dev_median_pct'], ' %')}, max. "
        f"{_num(report['price_dev_max_abs_pct'], ' %')})",
        f"Nur Mensch / nur System:    {report['human_only_lines']} / "
        f"{report['system_only_lines']} Zeilen",
        f"Zeit bis Angebot (Median):  Mensch "
        f"{_num(report['human_hours_median'], ' h')}"
        + (f" bzw. {_num(report['human_days_median'], ' Tage')}"
           if report["human_days_median"] is not None else "")
        + f" · System {_num(report['system_hours_median'], ' h')}",
        f"System-Entwürfe ohne Gegenstück: "
        f"{len(report['system_only_inquiries'])}", ""]
    for row in report["inquiries"]:
        out.append(
            f"- {row['reference']} → Anfrage {row['inquiry_id'][:8]} "
            f"({row['status']}): {row['same_article']}/"
            f"{row['human_lines']} gleiche Artikel, Menge gleich "
            f"{row['qty_equal']}, |Ø| Preis "
            f"{_num(row['price_dev_abs_mean_pct'], ' %')}, nur System "
            f"{row['system_only']}")
    if report["unresolved"]:
        out += ["", "Nicht zugeordnet:"]
        for item in report["unresolved"]:
            out.append(f"- {item['reference']}: {item['reason']} "
                       f"({item['lines']} Zeile(n))")
    out += ["", "Definitionen:"] + [f"- {d}" for d in DEFINITIONS]
    return "\n".join(out)


def to_xlsx(report: dict) -> bytes:
    import openpyxl
    from openpyxl.styles import Font

    from app.export import _text as cell_text

    def value(v):
        if isinstance(v, str):
            return cell_text(v)          # formula-injection safe
        if isinstance(v, bool):
            return "ja" if v else "nein"
        return v

    book = openpyxl.Workbook()
    overview = book.active
    overview.title = "Übersicht"
    for key in ("inquiries_compared", "human_lines", "resolved_lines",
                "unresolved_lines", "same_article", "same_article_pct",
                "qty_equal", "qty_equal_pct", "price_dev_abs_mean_pct",
                "price_dev_median_pct", "price_dev_max_abs_pct",
                "human_only_lines", "system_only_lines",
                "human_hours_median", "human_days_median",
                "system_hours_median"):
        overview.append([key, value(report[key])])
    overview.append(["system_only_inquiries",
                     len(report["system_only_inquiries"])])
    overview.append([])
    for definition in DEFINITIONS:
        overview.append([cell_text(definition)])

    sheets = {
        "Anfragen": (["Referenz", "Anfrage", "Status", "Angebotsversion",
                      "Positionen", "Zeilen Mensch", "Zeilen System",
                      "gleicher Artikel", "nur Mensch", "nur System",
                      "Menge gleich", "|Ø| Preisabw. %", "Mensch h",
                      "Mensch Tage", "System h"],
                     [[r["reference"], r["inquiry_id"], r["status"],
                       r["quote_version"], r["positions"],
                       r["human_lines"], r["system_lines"],
                       r["same_article"], r["human_only"],
                       r["system_only"], r["qty_equal"],
                       r["price_dev_abs_mean_pct"], r["human_hours"],
                       r["human_days"], r["system_hours"]]
                      for r in report["inquiries"]]),
        "Positionen": (["Anfrage", "Artikel", "Seite", "Menge Mensch",
                        "Menge System", "Menge gleich", "Preis Mensch",
                        "Preis System (netto)", "Abweichung %"],
                       [[r["inquiry_id"], row["article_no"], row["side"],
                         row["human_qty"], row["system_qty"],
                         row["qty_equal"], row["human_price"],
                         row["system_price"], row["price_dev_pct"]]
                        for r in report["inquiries"]
                        for row in r["lines"]]),
        "Nicht zugeordnet": (["Referenz", "Grund", "Zeilen", "Fundstellen"],
                             [[u["reference"], u["reason"], u["lines"],
                               ", ".join(u["rows"])]
                              for u in report["unresolved"]]),
        "Nur System": (["Anfrage"],
                       [[i] for i in report["system_only_inquiries"]]),
    }
    for title, (header, rows) in sheets.items():
        sheet = book.create_sheet(title)
        sheet.append(header)
        for cell in sheet[1]:
            cell.font = Font(bold=True)
        for row in rows:
            sheet.append([value(v) for v in row])
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()
