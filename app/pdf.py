"""Quote PDF — deterministic reportlab layout, ordentlich rather than
designed. Letterhead identity, logo, payment/delivery terms, validity and
footer lines come from config (per-customer at onboarding; obviously-demo
placeholders until then). Every page carries the footer lines and
"Seite X von Y". Labels, notation and the printed texts follow the
customer's language (app.customer_language): an 'en' inquiry receives a
'Quotation' with en-GB numbers; the German document is unchanged."""

import io
import logging
import pathlib
from datetime import timedelta
from xml.sax.saxutils import escape

from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as pdfcanvas
from reportlab.platypus import (
    Image,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)
from sqlalchemy import select

from app.config import printed, settings
from app.customer_language import (
    customer_language,
    fmt_date,
    fmt_money,
    fmt_pct,
    fmt_qty,
    unit_label,
)
from app.models import CatalogProduct, Inquiry, Position, Quote, QuoteLine
from app.time_utils import VIENNA

log = logging.getLogger(__name__)

# every visible label of the document, per language — the German set is
# byte for byte what the PDF always printed
LABELS = {
    "de": {
        "title": "Angebot",
        "version": "Version",
        "regarding": "Zu Ihrer Anfrage ({email})",
        "columns": ["Pos.", "Menge", "Artikel", "Einzelpreis", "Rabatt",
                    "Gesamt"],
        "total": "Gesamt netto",
        "terms": ("Alle Preise netto zzgl. MwSt. und Fracht. Lieferzeit "
                  "nach Absprache."),
        "unpriced": "Position(en) {nos}: Angebot folgt nach Rücksprache.",
        "valid": "Angebot gültig bis:",
        "payment": "Zahlungsbedingungen:",
        "delivery": "Lieferbedingungen:",
        "page": "Seite {number} von {total}",
    },
    "en": {
        "title": "Quotation",
        "version": "Version",
        "regarding": "Regarding your inquiry ({email})",
        "columns": ["Item", "Qty", "Article", "Unit price", "Discount",
                    "Total"],
        "total": "Total net",
        "terms": ("All prices net plus VAT and freight. Delivery time to "
                  "be agreed."),
        "unpriced": "Item(s) {nos}: quotation to follow after consultation.",
        "valid": "Quotation valid until:",
        "payment": "Payment terms:",
        "delivery": "Delivery terms:",
        "page": "Page {number} of {total}",
    },
}


def printed_text(german: str | None, english: str | None,
                 lang: str) -> str:
    """The printed text for the customer's language: the English
    counterpart when one is configured, else the German text — never a
    blank the customer would read as 'no terms'. '-' omits the line in
    either setting."""
    if lang == "en" and (english or "").strip():
        return printed(english)
    return printed(german)

PAGE_MARGIN = 20 * mm
FOOTER_BASE = 10 * mm          # baseline of the lowest footer line
FOOTER_LEADING = 3.6 * mm


def _numbered_canvas(footer_lines: list[str],
                     page_label: str = LABELS["de"]["page"]):
    """A canvas that defers page output until the page count is known,
    then stamps footer lines + 'Seite X von Y' on every page."""

    class NumberedCanvas(pdfcanvas.Canvas):
        def __init__(self, *args, **kwargs):
            super().__init__(*args, **kwargs)
            self._pages = []

        def showPage(self):
            self._pages.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._pages)
            for number, state in enumerate(self._pages, start=1):
                self.__dict__.update(state)
                self._footer(number, total)
                super().showPage()
            super().save()

        def _footer(self, number, total):
            width = self._pagesize[0]
            self.saveState()
            self.setFont("Helvetica", 7)
            self.setFillColor(colors.grey)
            y = FOOTER_BASE
            for line in reversed(footer_lines):
                self.drawString(PAGE_MARGIN, y, line)
                y += FOOTER_LEADING
            self.drawRightString(width - PAGE_MARGIN, FOOTER_BASE,
                                 page_label.format(number=number,
                                                   total=total))
            self.restoreState()

    return NumberedCanvas


def _logo(path: str):
    """The configured logo as a flowable, or None. A missing or broken
    file must never block a quote from going out — it is logged and the
    text letterhead stands alone."""
    if not path:
        return None
    try:
        file = pathlib.Path(path)
        if not file.is_file():
            raise FileNotFoundError(path)
        from reportlab.lib.utils import ImageReader
        width, height = ImageReader(str(file)).getSize()
        target_h = 16 * mm
        target_w = min(60 * mm, target_h * width / height)
        return Image(str(file), width=target_w,
                     height=target_w * height / width)
    except Exception as exc:          # noqa: BLE001 — branding is optional
        log.warning("Angebots-Logo nicht ladbar (%s): %s", path, exc)
        return None


def quote_date(quote: Quote):
    """The QUOTE's date, not today's: re-downloading an approved quote
    weeks later restamped it with the render date, moving a date the
    customer reads as binding (and that validity periods run from).
    Vienna local, like the follow-up mail that names the same date: a
    quote sent at 00:30 local is 22:30 UTC the previous day."""
    return (quote.sent_at or quote.created_at).astimezone(VIENNA).date()


def build_quote_pdf(session, inquiry: Inquiry, quote: Quote) -> bytes:
    from app.quoting import quote_number
    lang = customer_language(inquiry)
    labels = LABELS[lang]
    styles = getSampleStyleSheet()
    small = ParagraphStyle("small", parent=styles["Normal"], fontSize=8,
                           textColor=colors.grey)
    footer_lines = settings.company_footer_line_list
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer, pagesize=A4, topMargin=PAGE_MARGIN,
        bottomMargin=FOOTER_BASE + FOOTER_LEADING * (len(footer_lines) + 1)
        + 6 * mm,
        leftMargin=PAGE_MARGIN, rightMargin=PAGE_MARGIN,
        title=f"{labels['title']} {quote_number(inquiry)} v{quote.version}")

    lines = session.execute(select(QuoteLine).where(
        QuoteLine.quote_id == quote.id)).scalars().all()
    positions = {p.id: p for p in session.execute(select(Position).where(
        Position.inquiry_id == inquiry.id)).scalars()}

    rows = [list(labels["columns"])]
    for line in sorted(lines,
                       key=lambda ln: positions[ln.position_id].line_no):
        product = session.get(CatalogProduct, line.product_id)
        pos = positions[line.position_id]
        rows.append([
            str(pos.line_no),
            f"{fmt_qty(line.quantity, lang)} {unit_label(pos.unit, lang)}",
            # escape: reportlab's Paragraph parses a mini-markup, so a
            # catalog name containing angle brackets was swallowed as an
            # unknown tag — text silently missing from the customer's PDF
            Paragraph(f"{escape(product.article_no or '')}<br/>"
                      f"{escape(product.name or '')}", styles["Normal"]),
            f"{fmt_money(line.unit_price, lang)} EUR",
            (f"{fmt_pct(line.discount_pct, lang)} %" if line.discount_pct
             else "—"),
            f"{fmt_money(line.line_total, lang)} EUR",
        ])
    rows.append(["", "", "", "", labels["total"],
                 f"{fmt_money(quote.total_net, lang)} EUR"])

    table = Table(rows, colWidths=[12 * mm, 20 * mm, 72 * mm, 26 * mm,
                                   18 * mm, 26 * mm], repeatRows=1)
    table.setStyle(TableStyle([
        ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
        ("FONTNAME", (0, -1), (-1, -1), "Helvetica-Bold"),
        ("FONTSIZE", (0, 0), (-1, -1), 9),
        ("LINEBELOW", (0, 0), (-1, 0), 0.5, colors.black),
        ("LINEABOVE", (0, -1), (-1, -1), 0.5, colors.black),
        ("ALIGN", (3, 0), (-1, -1), "RIGHT"),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
    ]))

    unpriced = [p for p in positions.values()
                if p.id not in {ln.position_id for ln in lines}]

    dated = quote_date(quote)
    valid_until = dated + timedelta(days=settings.quote_validity_days)
    story = []
    logo = _logo(settings.company_logo_path)
    if logo is not None:
        logo.hAlign = "LEFT"
        story += [logo, Spacer(1, 3 * mm)]
    story += [
        Paragraph(escape(settings.company_name), styles["Title"]),
        Paragraph(escape(settings.company_address), small),
        Spacer(1, 8 * mm),
        Paragraph(f"<b>{labels['title']} "
                  f"{escape(quote_number(inquiry))}</b> — "
                  f"{labels['version']} {quote.version} — "
                  f"{fmt_date(dated, lang)}", styles["Heading2"]),
        Paragraph(labels["regarding"].format(
            email=escape(inquiry.sender_email or "")), styles["Normal"]),
        Spacer(1, 6 * mm),
        table,
        Spacer(1, 4 * mm),
        Paragraph(labels["terms"], styles["Normal"]),
    ]
    if unpriced:
        nos = ", ".join(str(p.line_no) for p in
                        sorted(unpriced, key=lambda p: p.line_no))
        story.append(Paragraph(labels["unpriced"].format(nos=nos),
                               styles["Normal"]))
    story += [
        Spacer(1, 4 * mm),
        Paragraph(f"<b>{labels['valid']}</b> "
                  f"{fmt_date(valid_until, lang)}", styles["Normal"]),
    ]
    # '-' switches a line off (empty = the code default, env_ignore_empty);
    # an 'en' customer reads the English counterpart when one is set
    payment = printed_text(settings.quote_payment_terms,
                           settings.quote_payment_terms_en, lang)
    delivery = printed_text(settings.quote_delivery_terms,
                            settings.quote_delivery_terms_en, lang)
    if payment:
        story.append(Paragraph(
            f"<b>{labels['payment']}</b> {escape(payment)}",
            styles["Normal"]))
    if delivery:
        story.append(Paragraph(
            f"<b>{labels['delivery']}</b> {escape(delivery)}",
            styles["Normal"]))
    footer = printed_text(settings.company_footer,
                          settings.company_footer_en, lang)
    story += [Spacer(1, 8 * mm)]
    if footer:
        story.append(Paragraph(escape(footer), small))

    doc.build(story, canvasmaker=_numbered_canvas(footer_lines,
                                                  labels["page"]))
    return buffer.getvalue()
