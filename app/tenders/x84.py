"""GAEB DA XML 84 writer (T6a, ratified 2026-08-09) — the priced-LV
return file a bidder submits, built as the INVERSE of our X83 parser
and verified against real files (structure from the official BVBS 3.2
Prüfdatei + a real converter-written X86, which shares the price-
carrying shape: Award/DP marks the phase, Item carries Qty·QU·UP·IT·
Description in sequence, totals live in Award/BoQ/BoQInfo/Totals,
the bidder in Award/OWN/Address).

Writer philosophy — the ECHO rule: the buyer's X83 tree is taken
verbatim (structure, texts, quantities untouched), only re-namespaced
DA83→DA84 with DP=84, prices injected per Item, totals and bidder
appended. What we do not have stays honestly absent: an unmatched or
unpriced position gets NO UP/IT — AVA software shows it unpriced, the
reviewer sees the gap, nothing is invented. Prices come from the SAME
matched-product × versioned-price-rules pipeline the quote side uses
(applied_rules transparency rides along in the returned manifest,
floor/discount alerts flag and never re-price)."""

import io
import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal

from sqlalchemy import select

from app.models import CatalogProduct, PriceRule, TenderPosition
from app.pricing import price_line
from app.quoting import resolve_cost
from app.tenders import safexml

CENT = Decimal("0.01")
_NS_RE = re.compile(r"\{(.+?)\}(.+)")


def _split(tag: str) -> tuple[str, str]:
    match = _NS_RE.match(tag)
    return (match.group(1), match.group(2)) if match else ("", tag)


@dataclass
class PricedPosition:
    rn: str
    article_no: str | None
    unit_price: Decimal | None
    line_total: Decimal | None
    applied_rules: dict = field(default_factory=dict)
    alerts: list = field(default_factory=list)
    note: str | None = None


def price_positions(session, positions: list[TenderPosition],
                    margin_floor_pct: float = 15.0,
                    discount_alert_pct: float = 20.0
                    ) -> list[PricedPosition]:
    """Auto-CHOSEN positions get a price via price_line (no customer
    relationship on a tender -> only generic rules apply); open sets
    and unmatched positions stay unpriced with the reason named."""
    # ALL rules, exactly as the quote path loads them: price_line's
    # _current_versions picks the newest version per identity and only
    # THEN honours `active`. Pre-filtering active in SQL hid a
    # deactivated v2 from that selection, so its superseded v1 came back
    # to life and discounted the bid at the old rate.
    rules = session.execute(select(PriceRule)).scalars().all()
    priced: list[PricedPosition] = []
    for position in positions:
        chosen = next((c for c in (position.match or [])
                       if c.get("chosen")), None)
        if chosen is None:
            open_count = len(position.match or [])
            priced.append(PricedPosition(
                rn=position.rn or "", article_no=None,
                unit_price=None, line_total=None,
                note=(f"Auswahl offen ({open_count} Kandidaten)"
                      if open_count else "kein Katalog-Treffer")))
            continue
        product = session.get(CatalogProduct, chosen["product_id"])
        if product is None or product.list_price is None:
            priced.append(PricedPosition(
                rn=position.rn or "", article_no=chosen.get("article_no"),
                unit_price=None, line_total=None,
                note="Produkt ohne Listenpreis"))
            continue
        if position.quantity is None or position.quantity == 0:
            # Menge offen (GAEB quantity_open / absent Qty): a line
            # total from an INVENTED quantity of 1 would poison the
            # Totals — unit price only, the AVA computes the total from
            # the bidder-entered quantity (review find)
            line = price_line(product, 1, rules, customer_id=None,
                              margin_floor_pct=margin_floor_pct,
                              discount_alert_pct=discount_alert_pct,
                              cost=resolve_cost(session, product))
            priced.append(PricedPosition(
                rn=position.rn or "", article_no=chosen.get("article_no"),
                unit_price=line.line_total, line_total=None,
                applied_rules=line.applied_rules, alerts=line.alerts,
                note="Menge offen — nur Einheitspreis"))
            continue
        line = price_line(product, position.quantity, rules,
                          customer_id=None,
                          margin_floor_pct=margin_floor_pct,
                          discount_alert_pct=discount_alert_pct,
                          cost=resolve_cost(session, product))
        effective_unit = (line.line_total /
                          Decimal(position.quantity)).quantize(
            CENT, ROUND_HALF_UP)
        priced.append(PricedPosition(
            rn=position.rn or "", article_no=chosen.get("article_no"),
            unit_price=effective_unit, line_total=line.line_total,
            applied_rules=line.applied_rules, alerts=line.alerts))
    return priced


def count_text_complements(x83_payload: bytes) -> int:
    """Bietertextergänzungen the buyer expects filled — the X84 writer
    does not fill them (V1); the count becomes a package to-do so the
    reviewer completes them in the AVA instead of never learning they
    exist (review find: silent drop)."""
    try:
        root = safexml.fromstring(x83_payload)
    except ET.ParseError:
        return 0
    return sum(1 for n in root.iter()
               if n.tag.rsplit("}", 1)[-1] == "TextComplement")


def _x84_q(ns: str, name: str) -> str:
    return f"{{{ns}}}{name}"


def _x84_local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _x84_find(node, name: str):
    return next((c for c in node if _x84_local(c.tag) == name), None)


def _x84_copy_text(source, target, ns: str, name: str) -> None:
    child = _x84_find(source, name)
    if child is not None and (child.text or "").strip():
        element = ET.SubElement(target, _x84_q(ns, name))
        element.text = child.text.strip()


def _write_gaeb_info(source_root, out_root, ns: str) -> None:
    from datetime import datetime, timezone

    source_info = _x84_find(source_root, "GAEBInfo")
    info = ET.SubElement(out_root, _x84_q(ns, "GAEBInfo"))
    for name in ("Version", "VersDate"):
        if source_info is not None:
            _x84_copy_text(source_info, info, ns, name)
    now = datetime.now(timezone.utc)
    ET.SubElement(info, _x84_q(ns, "Date")).text = now.date().isoformat()
    ET.SubElement(info, _x84_q(ns, "Time")).text = now.strftime("%H:%M:%S")
    ET.SubElement(info, _x84_q(ns, "ProgSystem")).text = "Supplier OS"
    ET.SubElement(info, _x84_q(ns, "ProgName")).text = "tender_package"


def _write_award_header(
    source_award, source_prj, award, ns: str, bidder: dict
) -> None:
    ET.SubElement(award, _x84_q(ns, "DP")).text = "84"
    award_info = ET.SubElement(award, _x84_q(ns, "AwardInfo"))
    source_award_info = _x84_find(source_award, "AwardInfo")
    if source_award_info is not None:
        _x84_copy_text(source_award_info, award_info, ns, "BoQID")
    currency = None
    for holder in (source_award_info, source_prj):
        if holder is not None and _x84_find(holder, "Cur") is not None:
            currency = _x84_find(holder, "Cur").text
            break
    ET.SubElement(award_info, _x84_q(ns, "Cur")).text = (
        currency or "EUR"
    ).strip()

    ctr = ET.SubElement(award, _x84_q(ns, "CTR"))
    address = ET.SubElement(ctr, _x84_q(ns, "Address"))
    for element, key in (("Name1", "name"), ("Street", "street"),
                         ("PCode", "pcode"), ("City", "city"),
                         ("Email", "email")):
        value = (bidder or {}).get(key)
        if value:
            ET.SubElement(address, _x84_q(ns, element)).text = str(value)


def _write_priced_item(
    item, itemlist_out, ns: str, rn_parts: tuple, prices_by_rn: dict
) -> Decimal:
    """Emit one DA84 `<Item>` skeleton with optional `<UP>`/`<IT>`, returning
    its line total contribution (Decimal(0) when unpriced or Menge-offen)."""
    item_rn = (item.get("RNoPart") or "").strip()
    index = (item.get("RNoIndex") or "").strip()
    rn = ".".join(p for p in rn_parts + (item_rn,) if p) + (
        f".{index}" if index else ""
    )
    out_item = ET.SubElement(itemlist_out, _x84_q(ns, "Item"))
    if item.get("ID"):
        out_item.set("ID", item.get("ID"))
    if item_rn:
        out_item.set("RNoPart", item_rn)
    if index:
        out_item.set("RNoIndex", index)
    entry = prices_by_rn.get(rn)
    if entry is None:
        return Decimal(0)
    ET.SubElement(out_item, _x84_q(ns, "UP")).text = f"{entry.unit_price:.3f}"
    if entry.line_total is None:
        return Decimal(0)
    ET.SubElement(out_item, _x84_q(ns, "IT")).text = f"{entry.line_total:.2f}"
    return entry.line_total


def _build_boq_body(
    source_body, target_parent, ns: str, rn_parts: tuple, prices_by_rn: dict
) -> Decimal:
    """Rebuild BoQBody: category hierarchy + Itemlist skeleton with prices;
    returns the subtree total (Totals per BoQCtgy is mandatory in DA84)."""
    body = ET.SubElement(target_parent, _x84_q(ns, "BoQBody"))
    subtotal = Decimal(0)
    itemlist_out = None
    for child in source_body:
        name = _x84_local(child.tag)
        if name == "BoQCtgy":
            part = (child.get("RNoPart") or "").strip()
            ctgy = ET.SubElement(body, _x84_q(ns, "BoQCtgy"))
            if child.get("ID"):
                ctgy.set("ID", child.get("ID"))
            if part:
                ctgy.set("RNoPart", part)
            ctgy_total = Decimal(0)
            for grandchild in child:
                if _x84_local(grandchild.tag) == "BoQBody":
                    ctgy_total += _build_boq_body(
                        grandchild, ctgy, ns, rn_parts + (part,), prices_by_rn
                    )
            totals = ET.SubElement(ctgy, _x84_q(ns, "Totals"))
            ET.SubElement(totals, _x84_q(ns, "Total")).text = f"{ctgy_total:.2f}"
            subtotal += ctgy_total
        elif name == "Itemlist":
            if itemlist_out is None:
                itemlist_out = ET.SubElement(body, _x84_q(ns, "Itemlist"))
            for item in child:
                if _x84_local(item.tag) == "Item":
                    subtotal += _write_priced_item(
                        item, itemlist_out, ns, rn_parts, prices_by_rn
                    )
    return subtotal


def write_x84(x83_payload: bytes, priced: list[PricedPosition],
              bidder: dict) -> bytes:
    """The buyer's X83 -> our X84, per the OFFICIAL DA84 rules."""
    source_root = safexml.fromstring(x83_payload)
    old_ns, _root_name = _split(source_root.tag)
    if "DA83" not in old_ns:
        raise ValueError(f"not an X83 document (namespace {old_ns})")
    source_dp = next(((n.text or "").strip() for n in source_root.iter()
                      if _split(n.tag)[1] == "DP"), "")
    if "DA83Z" in old_ns or source_dp.upper().endswith("Z"):
        raise ValueError("Zeitvertrags-LV (83Z) — ein X84Z mit Zu-/"
                         "Abschlag wird nicht erzeugt")
    new_ns = old_ns.replace("DA83", "DA84")

    prices_by_rn = {p.rn: p for p in priced
                    if p.unit_price is not None and p.rn}
    out_root = ET.Element(_x84_q(new_ns, "GAEB"))
    _write_gaeb_info(source_root, out_root, new_ns)

    source_prj = _x84_find(source_root, "PrjInfo")
    if source_prj is not None:
        prj = ET.SubElement(out_root, _x84_q(new_ns, "PrjInfo"))
        for name in ("NamePrj", "LblPrj"):
            _x84_copy_text(source_prj, prj, new_ns, name)

    source_award = _x84_find(source_root, "Award")
    if source_award is None:
        raise ValueError("X83 without Award element")
    award = ET.SubElement(out_root, _x84_q(new_ns, "Award"))
    _write_award_header(source_award, source_prj, award, new_ns, bidder)

    source_boq = _x84_find(source_award, "BoQ")
    if source_boq is None:
        raise ValueError("X83 without BoQ")
    boq = ET.SubElement(award, _x84_q(new_ns, "BoQ"))
    if source_boq.get("ID"):
        boq.set("ID", source_boq.get("ID"))

    source_boq_info = _x84_find(source_boq, "BoQInfo")
    boq_info = ET.SubElement(boq, _x84_q(new_ns, "BoQInfo"))
    if source_boq_info is not None:
        _x84_copy_text(source_boq_info, boq_info, new_ns, "Name")
        for bkdn in source_boq_info:
            if _x84_local(bkdn.tag) == "BoQBkdn":
                target = ET.SubElement(boq_info, _x84_q(new_ns, "BoQBkdn"))
                for sub in bkdn:
                    _x84_copy_text(bkdn, target, new_ns, _x84_local(sub.tag))

    grand_total = Decimal(0)
    for child in source_boq:
        if _x84_local(child.tag) == "BoQBody":
            grand_total += _build_boq_body(
                child, boq, new_ns, (), prices_by_rn
            )

    totals = ET.SubElement(boq_info, _x84_q(new_ns, "Totals"))
    ET.SubElement(totals, _x84_q(new_ns, "Total")).text = f"{grand_total:.2f}"

    ET.register_namespace("", new_ns)
    buffer = io.BytesIO()
    ET.ElementTree(out_root).write(buffer, encoding="utf-8",
                                   xml_declaration=True)
    return buffer.getvalue()


def price_table_xlsx(priced: list[PricedPosition],
                     positions: list[TenderPosition], path: str) -> None:
    """The universal fallback for platforms that take a spreadsheet:
    one row per position, unpriced rows carry their reason instead of
    invented numbers."""
    from openpyxl import Workbook

    # paired by POSITION, not by rn: price_positions returns exactly one
    # entry per input position in order, while position numbers repeat
    # across Lose and across LV documents — a dict keyed on rn silently
    # kept the last one and printed another position's price on the row
    by_position = dict(zip((id(p) for p in positions), priced, strict=True)) \
        if len(priced) == len(positions) else {}
    workbook = Workbook()
    sheet = workbook.active
    sheet.title = "Preisblatt"
    sheet.append(["Pos", "Menge", "Einheit", "Kurztext", "Artikel-Nr.",
                  "Einheitspreis EUR", "Gesamtpreis EUR", "Hinweis"])
    fallback = {p.rn: p for p in priced}
    for position in positions:
        entry = by_position.get(id(position)) \
            or fallback.get(position.rn or "")
        sheet.append([
            position.rn, float(position.quantity)
            if position.quantity is not None else None,
            position.unit, (position.short_text or "")[:120],
            entry.article_no if entry else None,
            # money stays Decimal end to end (openpyxl writes Decimal
            # as a numeric cell; float would betray the convention)
            entry.unit_price if entry else None,
            entry.line_total if entry else None,
            entry.note if entry else "kein Katalog-Treffer",
        ])
    workbook.save(path)
