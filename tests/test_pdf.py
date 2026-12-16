"""Quote PDF: valid PDF bytes whose text layer carries every line, total
and the letterhead — asserted by parsing our own output with pdfplumber
(the parser we already trust). DB-backed."""

import io
import uuid

import pytest
from sqlalchemy import select, text

from app.models import CatalogProduct, Position, QuoteLine
from app.pdf import build_quote_pdf
from app.quoting import build_quote, fmt_money_de
from app.state_machine import S, create_inquiry, transition
from app.workers.matching import run_matching

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

pytestmark = pytest.mark.skipif(not DB, reason="no database reachable")


@pytest.fixture()
def session(monkeypatch):
    import app.workers.queue as q
    monkeypatch.setattr(q, "enqueue", lambda *a, **k: None)
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


def test_pdf_contains_lines_totals_and_letterhead(session):
    inq = create_inquiry(
        session, actor="worker:test",
        sender_email=f"p@{uuid.uuid4().hex[:8]}-pdf.example")
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING):
        transition(session, inq, to, actor="worker:test")
    session.add(Position(
        inquiry_id=inq.id, line_no=1, quantity=7, unit="Stk",
        product_family="absperrklappe",
        specs={"dn": 100, "pn": 16, "werkstoff": "GGG40",
               "anschluss": "wafer"}, confidence={}))
    session.commit()
    run_matching(str(inq.id))
    quote, _, _ = build_quote(session, inq)
    session.commit()

    pdf = build_quote_pdf(session, inq, quote)
    assert pdf.startswith(b"%PDF")

    import pdfplumber
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        page_text = "\n".join(p.extract_text() or "" for p in doc.pages)

    (line,) = session.execute(select(QuoteLine).where(
        QuoteLine.quote_id == quote.id)).scalars().all()
    product = session.get(CatalogProduct, line.product_id)
    assert product.article_no in page_text
    # German notation on the customer's document ('990,00 EUR'), never
    # the English decimal point
    assert f"{fmt_money_de(quote.total_net)} EUR" in page_text
    assert f"{quote.total_net:.2f} EUR" not in page_text
    assert "Gesamt netto" in page_text
    from app.config import settings
    assert settings.company_name in page_text
    assert "7 Stk" in page_text


def _one_position_quote(session, product_name=None):
    inq = create_inquiry(
        session, actor="worker:test",
        sender_email=f"p@{uuid.uuid4().hex[:8]}-pdf.example")
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING):
        transition(session, inq, to, actor="worker:test")
    session.add(Position(
        inquiry_id=inq.id, line_no=1, quantity=7, unit="Stk",
        product_family="absperrklappe",
        specs={"dn": 100, "pn": 16, "werkstoff": "GGG40",
               "anschluss": "wafer"}, confidence={}))
    session.commit()
    run_matching(str(inq.id))
    quote, _, _ = build_quote(session, inq)
    session.commit()
    if product_name is not None:
        (line,) = session.execute(select(QuoteLine).where(
            QuoteLine.quote_id == quote.id)).scalars().all()
        session.get(CatalogProduct, line.product_id).name = product_name
        session.flush()
    return inq, quote


def _text_of(pdf):
    import pdfplumber
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        return "\n".join(p.extract_text() or "" for p in doc.pages)


def test_pdf_carries_the_quote_date_not_the_render_date(session):
    """Re-downloading an approved quote weeks later restamped it with
    today — moving a date the customer reads as binding, and that any
    validity period runs from."""
    from datetime import datetime, timedelta, timezone

    inq, quote = _one_position_quote(session)
    quote.sent_at = datetime.now(timezone.utc) - timedelta(days=40)
    session.flush()

    page_text = _text_of(build_quote_pdf(session, inq, quote))
    from zoneinfo import ZoneInfo
    vienna = ZoneInfo("Europe/Vienna")
    assert quote.sent_at.astimezone(vienna).strftime("%d.%m.%Y") in page_text
    assert datetime.now(timezone.utc).strftime("%d.%m.%Y") not in page_text


def test_pdf_date_is_vienna_local_across_midnight(session):
    """Sent at 00:30 Vienna = 22:30 UTC the previous day: the PDF said
    the 20th while the follow-up mail about the same quote said the
    21st."""
    from datetime import datetime, timezone

    inq, quote = _one_position_quote(session)
    quote.sent_at = datetime(2026, 7, 20, 22, 30, tzinfo=timezone.utc)
    session.flush()
    page_text = _text_of(build_quote_pdf(session, inq, quote))
    assert "21.07.2026" in page_text
    assert "20.07.2026" not in page_text


def test_catalog_markup_survives_into_the_pdf(session):
    """reportlab's Paragraph parses a mini-markup: angle brackets in a
    product name were swallowed as an unknown tag, so the text silently
    vanished from the customer's document."""
    inq, quote = _one_position_quote(
        session, product_name="Absperrklappe <Typ B> & Co")
    page_text = _text_of(build_quote_pdf(session, inq, quote))
    assert "<Typ B>" in page_text
    assert "& Co" in page_text


# ------------------------------------------------------------ branding (P9)

def _pages(pdf):
    import pdfplumber
    with pdfplumber.open(io.BytesIO(pdf)) as doc:
        return [(p.extract_text() or "", len(p.images)) for p in doc.pages]


def test_pdf_branding_validity_terms_and_footer(session, monkeypatch):
    from datetime import datetime, timezone

    from app.config import settings
    from app.quoting import quote_number
    monkeypatch.setattr(settings, "quote_validity_days", 14)
    monkeypatch.setattr(settings, "quote_payment_terms",
                        "10 Tage 2 % Skonto <netto 30 Tage>")
    monkeypatch.setattr(settings, "quote_delivery_terms", "frei Baustelle")
    monkeypatch.setattr(settings, "company_footer_lines",
                        "Bank DEMO IBAN AT00|UID ATU00000000")
    monkeypatch.setattr(settings, "company_name", "Müller & Söhne GmbH")
    inq, quote = _one_position_quote(session)
    quote.sent_at = datetime(2026, 9, 25, 9, 0, tzinfo=timezone.utc)
    session.flush()
    ((page_text, _),) = _pages(build_quote_pdf(session, inq, quote))
    assert "Angebot gültig bis: 09.10.2026" in page_text   # 25.09. + 14
    assert "10 Tage 2 % Skonto <netto 30 Tage>" in page_text  # escaped
    assert "Lieferbedingungen: frei Baustelle" in page_text
    assert "Bank DEMO IBAN AT00" in page_text
    assert "UID ATU00000000" in page_text
    assert "Seite 1 von 1" in page_text
    assert "Müller & Söhne GmbH" in page_text
    assert quote_number(inq) in page_text


def test_every_page_carries_footer_and_page_count(session, monkeypatch):
    from decimal import Decimal

    from app.config import settings
    monkeypatch.setattr(settings, "company_footer_lines", "Fußzeile DEMO")
    inq, quote = _one_position_quote(session)
    (line,) = session.execute(select(QuoteLine).where(
        QuoteLine.quote_id == quote.id)).scalars().all()
    for line_no in range(2, 46):              # enough rows for 2+ pages
        position = Position(inquiry_id=inq.id, line_no=line_no, quantity=1,
                            unit="Stk", specs={}, confidence={})
        session.add(position)
        session.flush()
        session.add(QuoteLine(quote_id=quote.id, position_id=position.id,
                              product_id=line.product_id,
                              quantity=Decimal(1),
                              unit_price=line.unit_price,
                              discount_pct=Decimal(0),
                              line_total=line.unit_price))
    session.flush()
    pages = _pages(build_quote_pdf(session, inq, quote))
    total = len(pages)
    assert total >= 2
    for number, (page_text, _) in enumerate(pages, start=1):
        assert f"Seite {number} von {total}" in page_text
        assert "Fußzeile DEMO" in page_text
    # the table header repeats on the follow-up page
    assert "Einzelpreis" in pages[1][0]


def test_logo_is_embedded_and_a_broken_path_never_blocks(session,
                                                         monkeypatch,
                                                         tmp_path):
    from PIL import Image

    from app.config import settings
    logo = tmp_path / "logo.png"
    Image.new("RGB", (300, 80), (20, 60, 120)).save(logo)
    inq, quote = _one_position_quote(session)
    monkeypatch.setattr(settings, "company_logo_path", str(logo))
    ((_, images),) = _pages(build_quote_pdf(session, inq, quote))
    assert images == 1
    monkeypatch.setattr(settings, "company_logo_path",
                        str(tmp_path / "fehlt.png"))
    ((page_text, images),) = _pages(build_quote_pdf(session, inq, quote))
    assert images == 0 and settings.company_name in page_text
