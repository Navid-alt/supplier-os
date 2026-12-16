"""Quote building, shared by the pricing worker and the review UI's
inline revisions. Versioning is INSERT-only: every rebuild creates the
next version; history is never edited. Per-line overrides (a reviewer
touching price or discount) are applied on top and recorded in the line's
applied_rules."""

from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

from sqlalchemy import func, select

from app.config import settings
from app.customer_language import (
    customer_language,
    fmt_money,
    fmt_pct,
    unit_label,
)
from app.customer_language import fmt_qty as fmt_qty_lang
from app.models import (
    CatalogCostPrice,
    CatalogImportBatch,
    CatalogProduct,
    Inquiry,
    MatchCandidate,
    Position,
    PriceRule,
    Quote,
    QuoteLine,
)
from app.pricing import (
    CENT,
    Cost,
    HistoryEntry,
    discount_history_alert,
    effective_discount_pct,
    evaluate_guards,
    net_unit_price,
    price_line,
    to_cent,
)
from app.time_utils import VIENNA

# alert kinds that describe the PRICE (re-judged when an override changes
# it); everything else — a rule that could not be evaluated — is about
# configuration and stays on the line. The KPI's price-alarm metrics
# (app.kpi.GUARD_ALERTS) count exactly these kinds.
PRICE_ALERT_KINDS = ("discount_anomaly", "margin_floor", "discount_history")
_PRICE_ALERT_KINDS = PRICE_ALERT_KINDS
# how many of the customer's most recent sent quotes feed the history
HISTORY_QUOTES = 50


def quote_number(inquiry) -> str:
    """Stable per inquiry across versions — the PDF, the mail and the ERP
    handover file name the same number, the version rides next to it."""
    return f"AN-{inquiry.id.hex[:8].upper()}"


def fmt_qty(quantity) -> str:
    """Decimal('7.000') -> '7', Decimal('2.500') -> '2.5' — Decimal keeps
    Numeric scale zeros under :g, so normalize first ('f' avoids the
    7E+2 exponent form normalize can produce)."""
    return format(Decimal(quantity).normalize(), "f")


# Customer-facing documents (quote mail, quote PDF, follow-up mails) use
# German notation: '1.234,50' — the customer read '990.00 EUR' before.
# The ERP handover file keeps its own configurable format (app.export).
_DE_SEPARATORS = str.maketrans(",.", ".,")


def fmt_money_de(value) -> str:
    """Decimal('8712') -> '8.712,00' (cent rounding half-up)."""
    amount = Decimal(value).quantize(CENT, ROUND_HALF_UP)
    return format(amount, ",.2f").translate(_DE_SEPARATORS)


def fmt_qty_de(quantity) -> str:
    """fmt_qty with a decimal comma: Decimal('2.500') -> '2,5'."""
    return fmt_qty(quantity).replace(".", ",")


def fmt_pct_de(value) -> str:
    """Decimal('12.00') -> '12', Decimal('12.50') -> '12,5'."""
    return fmt_qty_de(value)


def best_candidate_from_rows(rows: list[MatchCandidate]) -> MatchCandidate | None:
    """Pick the priceable candidate from a position's preloaded candidates:
    explicit reviewer choice first, else lowest-rank non-excluded hit."""
    eligible = [c for c in rows if c.chosen or c.layer != "ausgeschlossen"]
    if not eligible:
        return None
    return min(eligible, key=lambda c: (not c.chosen, c.rank))


def excluded_count_from_rows(rows: list[MatchCandidate]) -> int:
    """Count temperature-excluded candidates in a preloaded candidate list."""
    return sum(1 for c in rows if c.layer == "ausgeschlossen")


def best_candidate(session, position_id):
    # a temperature-EXCLUDED candidate is listed for the reviewer but is
    # never what gets priced — unless a human deliberately chose it
    return session.execute(
        select(MatchCandidate)
        .where(MatchCandidate.position_id == position_id)
        .where(MatchCandidate.chosen
               | (MatchCandidate.layer != "ausgeschlossen"))
        .order_by(MatchCandidate.chosen.desc(), MatchCandidate.rank)
    ).scalars().first()


def excluded_candidates(session, position_id) -> int:
    """How many of the position's candidates the matcher EXCLUDED (T-max
    below the stated temperature) — listed for the reviewer, never
    priced (best_candidate skips them)."""
    return session.execute(
        select(func.count()).select_from(MatchCandidate)
        .where(MatchCandidate.position_id == position_id,
               MatchCandidate.layer == "ausgeschlossen")).scalar_one()


def pricing_blocker(position, best, product,
                    excluded: int = 0) -> dict | None:
    """Why a position cannot be priced, as an alert — shared by the
    builder, the review bundle and the ERP handover file so all three
    name the same reason. None for a priceable position AND for an
    unmatched one (no candidate is its own, already visible state).
    `excluded` = excluded_candidates(): with no priceable candidate
    left, catalog hits that WERE found but excluded by temperature are
    named as such — the ERP file used to say 'kein Katalogtreffer'."""
    if position.quantity is None:
        # flag-never-guess at the last mile: extraction's quantity is
        # optional and gap_check never asks for it, so None reaches
        # here. QuoteLine.quantity is NOT NULL, so pricing this line
        # meant inventing "1 Stk" and sending the customer a firm total
        # for a piece count they never named. x84 already refuses to
        # invent a quantity (Menge offen -> unit price only); the quote
        # side now refuses too, via the honest unpriced channel.
        return {"kind": "quantity_missing",
                "note": "Menge fehlt — Position nicht bepreist"}
    if best is None:
        if excluded:
            return {"kind": "candidates_excluded", "count": int(excluded),
                    "note": "Katalogtreffer ausgeschlossen (Temperatur) "
                            "— Position nicht bepreist"}
        return None
    if product is None or not product.list_price:
        # catalog_product.list_price is nullable and real DATANORM
        # imports ship articles without one. A NULL crashed the whole
        # build with TypeError (stranding the inquiry at pricing), and
        # a 0.00 produced a line offering the customer 0.00 EUR. Same
        # honest channel as a missing quantity: no invented price.
        return {"kind": "list_price_missing",
                "article_no": getattr(product, "article_no", None),
                "note": "Kein Listenpreis im Katalog — Position "
                        "nicht bepreist"}
    return None


def _cost_from_parts(product, entry: CatalogCostPrice | None,
                     batch: CatalogImportBatch | None) -> Cost | None:
    """Shared newest-evidence-wins cost selection between `resolve_cost`
    and the bulk-preloaded quote builder."""
    snapshot = product.cost_price
    if entry is None:
        return Cost(snapshot, "Katalog") if snapshot else None
    if snapshot and batch is not None and batch.created_at > entry.valid_from:
        return Cost(snapshot, "Katalog")
    since = entry.valid_from.astimezone(VIENNA).strftime("%d.%m.%Y")
    return Cost(entry.cost_price,
                f"EK-Liste {entry.source_filename or ''} ab {since}".replace(
                    "  ", " "))


def resolve_cost(session, product, at=None) -> Cost | None:
    """The Einkaufspreis the margin guard judges against. Two sources:
    the catalog_cost_price overlay (EK lists, INSERT-only) and the
    product's own cost_price snapshot from its import. NEWEST EVIDENCE
    WINS — the overlay entry valid at `at` against the snapshot dated by
    its batch's import time — so a fresh catalog export with EK columns
    is not shadowed by an EK list from months before, nor the reverse.
    Keyed by article_no across batches: the EK is a fact about the
    article, not about one catalog generation."""
    at = at or datetime.now(timezone.utc)
    entry = session.execute(
        select(CatalogCostPrice)
        .where(CatalogCostPrice.article_no == product.article_no,
               CatalogCostPrice.valid_from <= at)
        .order_by(CatalogCostPrice.valid_from.desc(),
                  CatalogCostPrice.created_at.desc(),
                  CatalogCostPrice.id.desc())
        .limit(1)).scalars().first()
    batch = (
        session.get(CatalogImportBatch, product.import_batch_id)
        if entry is not None and product.cost_price else None
    )
    return _cost_from_parts(product, entry, batch)


def customer_history(session, customer_id, exclude_inquiry_id,
                     limit_quotes: int = HISTORY_QUOTES) -> list:
    """Every line the customer actually RECEIVED: the latest SENT version
    of each other inquiry (revisions of one inquiry are negotiation, not
    history; this inquiry's own versions are never its own reference)."""
    if customer_id is None:
        return []
    sent = session.execute(
        select(Quote.id, Quote.inquiry_id, Quote.version, Quote.sent_at)
        .join(Inquiry, Inquiry.id == Quote.inquiry_id)
        .where(Inquiry.customer_id == customer_id,
               Inquiry.id != exclude_inquiry_id,
               Quote.sent_at.is_not(None))).all()
    latest: dict[Any, Any] = {}
    for row in sent:
        kept = latest.get(row.inquiry_id)
        if kept is None or row.version > kept.version:
            latest[row.inquiry_id] = row
    quotes = sorted(latest.values(), key=lambda r: (r.sent_at, str(r.id)),
                    reverse=True)[:limit_quotes]
    if not quotes:
        return []
    sent_at = {q.id: q.sent_at for q in quotes}
    entries = []
    for line, product in session.execute(
            select(QuoteLine, CatalogProduct)
            .join(CatalogProduct, QuoteLine.product_id == CatalogProduct.id)
            .where(QuoteLine.quote_id.in_(list(sent_at)))).all():
        entries.append(HistoryEntry(
            article_no=product.article_no,
            rabattgruppe=product.rabattgruppe,
            family=product.product_family,
            pct=effective_discount_pct(product.list_price, line.unit_price,
                                       line.discount_pct),
            sent_at=sent_at[line.quote_id],
            ref=f"{line.quote_id}:{line.position_id}"))
    return entries


def inherited_overrides(session, inquiry_id, reset_position_id=None) -> dict:
    """Overrides a reviewer already made, read back off the CURRENT quote
    version. Every edit builds a fresh version from the rules, so without
    this an earlier manual price on line A silently reverted to list the
    moment the reviewer touched line B.

    reset_position_id drops that one position's override on purpose: when
    its spec or its chosen product changes, an old unit price refers to a
    product that is no longer offered and must not be carried over."""
    quote = current_quote(session, inquiry_id)
    if quote is None:
        return {}
    carried = {}
    for line in session.execute(
            select(QuoteLine).where(QuoteLine.quote_id == quote.id)).scalars():
        override = (line.applied_rules or {}).get("override")
        if override and str(line.position_id) != str(reset_position_id):
            carried[str(line.position_id)] = override
    return carried


@dataclass
class _QuoteContext:
    best_by_position: dict = field(default_factory=dict)
    excluded_by_position: dict = field(default_factory=dict)
    products: dict = field(default_factory=dict)
    cost_entries: dict = field(default_factory=dict)
    batches: dict = field(default_factory=dict)


def _preload_quote_context(session, positions: list[Position]) -> _QuoteContext:
    """Bulk-load candidates, products, cost overlays, and import batches
    for all positions in a constant ~4 queries instead of ~5 per position."""
    ctx = _QuoteContext()
    if not positions:
        return ctx
    position_ids = [p.id for p in positions]
    candidates_by_pos: dict = {}
    for cand in session.execute(
        select(MatchCandidate)
        .where(MatchCandidate.position_id.in_(position_ids))
        .order_by(MatchCandidate.rank)
    ).scalars():
        candidates_by_pos.setdefault(cand.position_id, []).append(cand)

    product_ids = set()
    for pos in positions:
        rows = candidates_by_pos.get(pos.id, [])
        ctx.excluded_by_position[pos.id] = excluded_count_from_rows(rows)
        best = best_candidate_from_rows(rows)
        if best is not None:
            ctx.best_by_position[pos.id] = best
            product_ids.add(best.product_id)

    if not product_ids:
        return ctx

    ctx.products = {
        p.id: p
        for p in session.execute(
            select(CatalogProduct).where(CatalogProduct.id.in_(product_ids))
        ).scalars()
    }
    article_nos = {
        p.article_no for p in ctx.products.values() if p.article_no
    }
    if article_nos:
        at = datetime.now(timezone.utc)
        for entry in session.execute(
            select(CatalogCostPrice)
            .where(
                CatalogCostPrice.article_no.in_(article_nos),
                CatalogCostPrice.valid_from <= at,
            )
            .order_by(
                CatalogCostPrice.valid_from.desc(),
                CatalogCostPrice.created_at.desc(),
                CatalogCostPrice.id.desc(),
            )
        ).scalars():
            ctx.cost_entries.setdefault(entry.article_no, entry)

    batch_ids = {
        p.import_batch_id
        for p in ctx.products.values()
        if (
            p.import_batch_id is not None
            and p.cost_price
            and p.article_no in ctx.cost_entries
        )
    }
    if batch_ids:
        ctx.batches = {
            b.id: b
            for b in session.execute(
                select(CatalogImportBatch).where(
                    CatalogImportBatch.id.in_(batch_ids)
                )
            ).scalars()
        }
    return ctx


def _apply_override_and_guards(
    position: Position, product: CatalogProduct, priced, cost: Cost | None,
    override: dict | None,
) -> tuple[Decimal, Decimal, Decimal, dict]:
    """Apply an optional reviewer override at column scale and re-run
    floor/anomaly guards against the effective final price."""
    unit_price, discount_pct = priced.unit_price, priced.discount_pct
    line_total = priced.line_total
    applied = dict(priced.applied_rules)
    applied["alerts"] = list(priced.alerts)
    if override:
        if "discount_pct" in override:
            discount_pct = to_cent(override["discount_pct"])
        if "unit_price" in override:
            unit_price = to_cent(override["unit_price"])
        effective_unit = net_unit_price(unit_price, discount_pct)
        qty = position.quantity if position.quantity is not None else Decimal(1)
        line_total = (effective_unit * qty).quantize(CENT, ROUND_HALF_UP)
        applied["override"] = override
        applied["alerts"] = [
            a for a in applied["alerts"]
            if a.get("kind") not in _PRICE_ALERT_KINDS
        ] + evaluate_guards(
            effective_unit, discount_pct, product,
            priced.margin_floor_pct, settings.discount_alert_pct,
            cost=cost, floor_source=priced.floor_source)
    return unit_price, discount_pct, line_total, applied


def build_quote(session, inquiry: Inquiry, overrides: dict | None = None):
    """Create the NEXT quote version from current matches. overrides:
    {position_id: {"discount_pct": x} | {"unit_price": y}} — reviewer
    overrides, recorded transparently. Returns (quote, alerts, unpriced)."""
    overrides = overrides or {}
    positions = session.execute(
        select(Position).where(Position.inquiry_id == inquiry.id)
        .order_by(Position.line_no)).scalars().all()
    rules = session.execute(select(PriceRule)).scalars().all()

    prev_version = session.execute(
        select(func.max(Quote.version))
        .where(Quote.inquiry_id == inquiry.id)).scalar() or 0
    quote = Quote(inquiry_id=inquiry.id, version=prev_version + 1,
                  status="draft")
    session.add(quote)
    session.flush()

    ctx = _preload_quote_context(session, positions)
    total = Decimal("0")
    alerts, unpriced = [], []
    history = customer_history(session, inquiry.customer_id, inquiry.id)
    for position in positions:
        best = (ctx.best_by_position.get(position.id)
                if position.quantity is not None else None)
        product = (ctx.products.get(best.product_id)
                   if best is not None else None)
        blocker = pricing_blocker(
            position, best, product,
            ctx.excluded_by_position.get(position.id, 0)
            if best is None and position.quantity is not None else 0)
        if blocker is not None or best is None or product is None:
            unpriced.append(position.line_no)
            if blocker is not None:
                alerts.append({"line_no": position.line_no, **blocker})
            continue
        cost = _cost_from_parts(
            product,
            ctx.cost_entries.get(product.article_no),
            ctx.batches.get(product.import_batch_id),
        )
        priced = price_line(
            product, position.quantity, rules,
            customer_id=inquiry.customer_id,
            margin_floor_pct=settings.margin_floor_pct,
            discount_alert_pct=settings.discount_alert_pct, cost=cost)

        unit_price, discount_pct, line_total, applied = (
            _apply_override_and_guards(
                position, product, priced, cost, overrides.get(str(position.id))
            )
        )
        # the history check judges the FINAL price too: a negotiated unit
        # price is exactly the deviation it exists to surface
        history_alert = discount_history_alert(
            history, product,
            effective_discount_pct(product.list_price, unit_price,
                                   discount_pct),
            threshold_pp=settings.discount_history_alert_pp,
            window=settings.discount_history_window)
        if history_alert is not None:
            applied["alerts"].append(history_alert)
        applied["match"] = {"layer": best.layer, "chosen": best.chosen,
                            "reasoning": best.reasoning}
        session.add(QuoteLine(
            quote_id=quote.id, position_id=position.id,
            product_id=best.product_id,
            quantity=position.quantity or 1,
            unit_price=unit_price, discount_pct=discount_pct,
            line_total=line_total, applied_rules=applied))
        total += line_total
        alerts.extend(
            {"line_no": position.line_no, **alert}
            for alert in applied.get("alerts", [])
        )

    quote.total_net = total
    session.flush()
    return quote, alerts, unpriced


def current_quote(session, inquiry_id):
    return session.execute(
        select(Quote).where(Quote.inquiry_id == inquiry_id)
        .order_by(Quote.version.desc())).scalars().first()


# The quote mail's phrases per customer language. The German set is
# the wording the customer always read; the English set is its
# equivalent for an 'en' inquiry (en-GB notation via fmt_* with lang).
QUOTE_MAIL_TEXTS = {
    "de": {
        "intro": ("Sehr geehrte Damen und Herren,\n\n"
                  "vielen Dank für Ihre Anfrage. Gerne bieten wir Ihnen "
                  "an:\n\n"),
        "row": "Pos. {no}: {qty} {unit} {name}\n",
        "discounted": ("        Listenpreis {list_price} EUR abzgl. {pct} % "
                       "Rabatt = {net} EUR/{unit} — Gesamt {total} EUR"),
        "plain": "        Einzelpreis {list_price} EUR — Gesamt {total} EUR",
        "sum": "\n\nGesamtsumme netto: {total} EUR",
        "terms": "\nPreise zzgl. MwSt. und Fracht. Lieferzeit nach Absprache.",
        "unpriced": ("\n\nZu Position(en) {nos} erstellen wir Ihnen gerne "
                     "ein gesondertes Angebot — hier stimmen wir uns kurz "
                     "mit Ihnen ab."),
        "outro": "\n\nWir freuen uns auf Ihre Rückmeldung.",
    },
    "en": {
        "intro": ("Dear Sir or Madam,\n\n"
                  "Thank you for your inquiry. We are pleased to quote as "
                  "follows:\n\n"),
        "row": "Item {no}: {qty} {unit} {name}\n",
        "discounted": ("        List price {list_price} EUR less {pct} % "
                       "discount = {net} EUR/{unit} — Total {total} EUR"),
        "plain": "        Unit price {list_price} EUR — Total {total} EUR",
        "sum": "\n\nTotal net: {total} EUR",
        "terms": "\nPrices net plus VAT and freight. Delivery time to be "
                 "agreed.",
        "unpriced": ("\n\nFor item(s) {nos} we will gladly prepare a "
                     "separate quotation — we will get in touch with you "
                     "briefly on this."),
        "outro": "\n\nWe look forward to hearing from you.",
    },
}


def quote_email_body(session, inquiry: Inquiry, quote: Quote) -> str:
    """The quote mail's text in the customer's language
    (app.customer_language): German for 'de'/'other', English with
    en-GB notation for 'en'."""
    lang = customer_language(inquiry)
    texts = QUOTE_MAIL_TEXTS[lang]
    lines = session.execute(
        select(QuoteLine).where(QuoteLine.quote_id == quote.id)
    ).scalars().all()
    positions = {p.id: p for p in session.execute(
        select(Position).where(Position.inquiry_id == inquiry.id)).scalars()}
    product_ids = {ln.product_id for ln in lines if ln.product_id is not None}
    products = (
        {
            p.id: p
            for p in session.execute(
                select(CatalogProduct).where(CatalogProduct.id.in_(product_ids))
            ).scalars()
        }
        if product_ids else {}
    )
    rows = []
    for line in sorted(lines, key=lambda ln: positions[ln.position_id].line_no):
        product = products.get(line.product_id)
        pos = positions[line.position_id]
        unit = unit_label(pos.unit, lang)
        # unit_price is the LIST price; the discount is what turns it into
        # the price we actually charge. Calling the list price "inkl.
        # Rabatt" made the line contradict itself — Einzelpreis x Menge
        # did not equal Gesamt in the mail the customer receives.
        if line.discount_pct:
            net_unit = net_unit_price(line.unit_price, line.discount_pct)
            preis = texts["discounted"].format(
                list_price=fmt_money(line.unit_price, lang),
                pct=fmt_pct(line.discount_pct, lang),
                net=fmt_money(net_unit, lang), unit=unit,
                total=fmt_money(line.line_total, lang))
        else:
            preis = texts["plain"].format(
                list_price=fmt_money(line.unit_price, lang),
                total=fmt_money(line.line_total, lang))
        product_name = (
            product.name if product is not None else (pos.free_text or "")
        )
        rows.append(texts["row"].format(
            no=pos.line_no, qty=fmt_qty_lang(line.quantity, lang),
            unit=unit, name=product_name) + preis)
    unpriced = [p for p in positions.values()
                if p.id not in {ln.position_id for ln in lines}]
    tail = ""
    if unpriced:
        nos = ", ".join(str(p.line_no) for p in
                        sorted(unpriced, key=lambda p: p.line_no))
        tail = texts["unpriced"].format(nos=nos)
    return (
        texts["intro"]
        + "\n\n".join(rows)
        + texts["sum"].format(total=fmt_money(quote.total_net, lang))
        + texts["terms"]
        + tail
        + texts["outro"]
    )
