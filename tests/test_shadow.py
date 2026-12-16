"""Shadow operation (pilot weeks 2-3): SHADOW_MODE forces the mail sink —
no mail can leave even with SMTP_HOST set — and the UI shows the
banner; the staff's actually-sent quotes import INSERT-only and the
report compares them with the system's drafts, honest about every
reference it could not match. DB parts auto-skip without a database."""

import io
import pathlib
import re
import uuid
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from zoneinfo import ZoneInfo

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

import app.mailer as mailer_mod
from app import mailsink, shadow
from app.auth import SESSION_COOKIE, make_session_token
from app.config import settings
from app.main import app
from app.models import (
    CatalogProduct,
    Customer,
    Inquiry,
    Quote,
    QuoteLine,
    ShadowQuoteLine,
)
from app.state_machine import create_inquiry

ROOT = pathlib.Path(__file__).resolve().parent.parent
VIENNA = ZoneInfo("Europe/Vienna")
REVIEWER = "chef@example.com"

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

db = pytest.mark.skipif(not DB, reason="no database reachable")


class NoSMTP:
    def __init__(self, *a, **k):
        raise AssertionError("no mail may leave in shadow operation")


@pytest.fixture()
def shadow_box(tmp_path, monkeypatch):
    """Shadow on, a REAL-looking SMTP account configured, sink dir empty."""
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    monkeypatch.setattr(settings, "shadow_mode", True)
    monkeypatch.setattr(settings, "mail_sink_dir", "")
    monkeypatch.setattr(settings, "smtp_host", "smtp.kunde-live.example")
    monkeypatch.setattr(settings, "smtp_user", "angebote@firma.example")
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", REVIEWER)
    monkeypatch.setattr(mailer_mod.smtplib, "SMTP", NoSMTP)
    return tmp_path / mailsink.DEFAULT_DIR


@pytest.fixture()
def client(shadow_box):
    c = TestClient(app)
    c.cookies.set(SESSION_COOKIE, make_session_token(REVIEWER))
    return c


@pytest.fixture()
def no_queue(monkeypatch):
    import app.workers.queue as q
    monkeypatch.setattr(q, "enqueue", lambda *a, **k: None)
    monkeypatch.setattr(q, "enqueue_at", lambda *a, **k: None)


@pytest.fixture()
def session():
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


# ------------------------------------------------------ no mail leaves

def test_shadow_mode_forces_the_sink_even_with_smtp_host(shadow_box):
    assert mailsink.active()
    mailer_mod._deliver("kunde@kunde.example", "Ihr Angebot", "x",
                        kind="quote")
    mailer_mod.send_internal_email(REVIEWER, "Nachfassen", "x",
                                   kind="reminder")
    mailer_mod.send_magic_link(REVIEWER, "http://x/auth/callback?token=t")
    assert len(list(shadow_box.glob("*.eml"))) == 3


def test_login_request_in_shadow_mode_is_sunk(client, shadow_box):
    response = TestClient(app).post("/auth/request-link",
                                    json={"email": REVIEWER})
    assert response.status_code == 200
    (sunk,) = shadow_box.glob("*_login_*.eml")
    assert sunk.exists()


@db
def test_shadow_quote_approval_never_reaches_smtp(client, shadow_box,
                                                  session, no_queue):
    from tests.test_review_workflow import reviewed_inquiry
    iid = reviewed_inquiry(session)
    assert client.post(f"/inquiries/{iid}/approve").status_code == 200
    session.expire_all()
    assert session.get(Inquiry, iid).status == "sent"
    assert len(list(shadow_box.glob("*_quote_*.eml"))) == 1


def test_mode_endpoint_and_banner(client, monkeypatch):
    assert TestClient(app).get("/ops/mode").status_code == 401
    assert client.get("/ops/mode").json() == {"shadow_mode": True,
                                              "mail_sink": True}
    monkeypatch.setattr(settings, "shadow_mode", False)
    assert client.get("/ops/mode").json() == {"shadow_mode": False,
                                              "mail_sink": False}
    app_tsx = (ROOT / "ui" / "src" / "App.tsx").read_text(encoding="utf-8")
    assert "mode?.shadow_mode" in app_tsx
    assert 't("app.shadowBanner")' in app_tsx
    # the banner's German wording lives in the core dictionary
    core_ts = (ROOT / "ui" / "src" / "i18n" / "core.ts").read_text(encoding="utf-8")
    assert re.search(r'shadowBanner:\s*\{\s*de:\s*"Schattenbetrieb — es werden '
                     r'keine Mails versendet"', core_ts)


def test_shadow_mode_is_off_by_default():
    from app.config import Settings
    assert Settings.model_fields["shadow_mode"].default is False


# ------------------------------------------------------------ parsing

def test_header_aliases_and_mapping():
    header = ["Vorgang", "Art.-Nr.", "Menge", "EP netto", "Versendet am"]
    with pytest.raises(shadow.ShadowImportError):
        shadow.resolve_columns(header, {"unit_price": "Preis"})
    columns = shadow.resolve_columns(header, {"unit_price": "EP netto"})
    assert columns == {"unit_price": 3, "inquiry_ref": 0, "article_no": 1,
                       "quantity": 2, "sent_at": 4}
    assert shadow.parse_mapping("article_no=Material, quantity=Stk") == \
        {"article_no": "Material", "quantity": "Stk"}
    with pytest.raises(shadow.ShadowImportError):
        shadow.parse_mapping("preis=EP")


def test_mixed_separators_take_the_last_one_as_decimal_mark():
    """An English-locale export's '1,234.50' was read as 1.2345 (every
    comma treated as German decimal, every dot dropped): a valid number,
    so the row imported silently 1000x off and the report showed a
    +100,000 % deviation on a correct line."""
    assert shadow._decimal("1,234.50", "p") == Decimal("1234.50")
    assert shadow._decimal("EUR 1,234.50", "p") == Decimal("1234.50")
    assert shadow._decimal("1,000.00", "q") == Decimal("1000.00")
    assert shadow._decimal("1,234,567.8", "p") == Decimal("1234567.8")
    assert shadow._decimal("1.234,50", "p") == Decimal("1234.50")
    assert shadow._decimal("1.234.567,8 €", "p") == Decimal("1234567.8")
    assert shadow._decimal("12,5", "p") == Decimal("12.5")
    # a mix that groups neither way is reported, never guessed
    for garbled in ("1.23,50", "1,23.50", "1,234.567,8", "12.345.6,7"):
        with pytest.raises(ValueError, match="nicht eindeutig"):
            shadow._decimal(garbled, "p")


def test_number_and_time_parsing():
    assert shadow._decimal("1.234,50 €", "p") == Decimal("1234.50")
    assert shadow._decimal("12 Stk", "q") == Decimal("12")
    assert shadow._decimal("2.5", "q") == Decimal("2.5")
    assert shadow._decimal(3.25, "p") == Decimal("3.25")
    with pytest.raises(ValueError):
        shadow._decimal("zwölf", "q")
    moment, precision = shadow._sent_at("01.10.2026 14:30")
    assert precision == "minute"
    assert moment == datetime(2026, 10, 1, 12, 30, tzinfo=timezone.utc)
    moment, precision = shadow._sent_at("2026-10-01")
    assert precision == "day"
    _, precision = shadow._sent_at(datetime(2026, 10, 1))   # xlsx date cell
    assert precision == "day"
    with pytest.raises(ValueError):
        shadow._sent_at("gestern")


# ------------------------------------------------------------ import

def _write_csv(path, rows):
    path.write_text("\n".join(";".join(r) for r in rows) + "\n",
                    encoding="utf-8")
    return path


@db
def test_import_is_insert_only_reports_rejects_and_refuses_twice(
        session, tmp_path):
    csv_path = _write_csv(tmp_path / "export.csv", [
        ["Vorgang", "Artikelnr", "Menge", "EP", "Versendet am"],
        ["abc12345", "A-1", "5", "12,50", "01.10.2026 14:30"],
        ["abc12345", "A-2", "zwei", "1,00", "01.10.2026 14:30"],
        ["abc12345", "", "1", "1,00", "01.10.2026"],
        ["abc12345", "A-3", "1", "1,00", "irgendwann"],
    ])
    result = shadow.import_file(session, csv_path)
    assert result.imported == 1
    assert [row for row, _ in result.rejected] == [3, 4, 5]
    assert "quantity" in result.rejected[0][1]
    (line,) = session.execute(select(ShadowQuoteLine).where(
        ShadowQuoteLine.import_run == result.import_run)).scalars().all()
    assert (line.article_no, line.quantity, line.unit_price) == \
        ("A-1", Decimal("5.000"), Decimal("12.5000"))
    assert line.sent_at_precision == "minute" and line.row_no == 2
    with pytest.raises(shadow.ShadowImportError):
        shadow.import_file(session, csv_path)             # same file again
    again = shadow.import_file(session, csv_path, force=True)
    assert again.imported == 1 and again.import_run != result.import_run


@db
def test_import_reads_an_english_locale_export(session, tmp_path):
    csv_path = tmp_path / "english.csv"
    csv_path.write_text(
        "reference,article,qty,unit_price,sent\n"
        '"abc12345","A-1","1,000.00","1,234.50","01.10.2026"\n'
        '"abc12345","A-2","5","1,23.50","01.10.2026"\n', encoding="utf-8")
    result = shadow.import_file(session, csv_path)
    assert result.imported == 1
    assert [row for row, _ in result.rejected] == [3]
    (line,) = session.execute(select(ShadowQuoteLine).where(
        ShadowQuoteLine.import_run == result.import_run)).scalars().all()
    assert (line.quantity, line.unit_price) == \
        (Decimal("1000.000"), Decimal("1234.5000"))


@db
def test_import_refuses_files_without_the_needed_columns(session, tmp_path):
    no_ref = _write_csv(tmp_path / "a.csv", [
        ["Artikelnr", "Menge", "EP", "Versendet am"],
        ["A-1", "5", "1", "01.10.2026"]])
    with pytest.raises(shadow.ShadowImportError, match="Referenzspalte"):
        shadow.import_file(session, no_ref)
    no_price = _write_csv(tmp_path / "b.csv", [
        ["Vorgang", "Artikelnr", "Menge", "Versendet am"],
        ["x", "A-1", "5", "01.10.2026"]])
    with pytest.raises(shadow.ShadowImportError, match="unit_price"):
        shadow.import_file(session, no_price)


# ------------------------------------------------------------ report

def _system_article(session, iid):
    quote = session.execute(select(Quote).where(
        Quote.inquiry_id == iid).order_by(Quote.version.desc())
    ).scalars().first()
    line = session.execute(select(QuoteLine).where(
        QuoteLine.quote_id == quote.id)).scalars().first()
    article = session.get(CatalogProduct, line.product_id).article_no
    net = (line.unit_price * (1 - line.discount_pct / 100)).quantize(
        Decimal("0.01"))
    return article, line.quantity, net


@db
def test_report_compares_per_inquiry_and_is_honest_about_the_rest(
        session, tmp_path, no_queue, monkeypatch):
    from tests.test_review_workflow import reviewed_inquiry
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path))
    iid = reviewed_inquiry(session)                     # draft in review
    inquiry = session.get(Inquiry, iid)
    article, quantity, net = _system_article(session, iid)
    human_price = (net * Decimal("1.10")).quantize(Decimal("0.01"))
    sent = (inquiry.created_at + timedelta(hours=3)).astimezone(VIENNA)
    message_id = inquiry.messages[0].message_id_header.strip("<>")
    csv_path = _write_csv(tmp_path / "vergleich.csv", [
        ["Vorgang", "Artikelnr", "Menge", "EP", "Versendet am"],
        [str(iid)[:8], f" {article.lower()} ", str(quantity).replace(".", ","),
         str(human_price).replace(".", ","), f"{sent:%d.%m.%Y %H:%M}"],
        [message_id, "XYZ-999", "1", "12,50", f"{sent:%d.%m.%Y %H:%M}"],
        ["unbekannt-123", "A-1", "1", "1", f"{sent:%d.%m.%Y}"],
        ["00000000-0000-0000-0000-000000000000", "A-1", "1", "1",
         f"{sent:%d.%m.%Y}"],
    ])
    shadow.import_file(session, csv_path)
    # an overlapping second export repeats one line: counted once
    overlap = _write_csv(tmp_path / "overlap.csv", [
        ["Vorgang", "Artikelnr", "Menge", "EP", "Versendet am"],
        [message_id, "XYZ-999", "1", "12,50", f"{sent:%d.%m.%Y %H:%M}"]])
    shadow.import_file(session, overlap)

    today = sent.date()
    report = shadow.build_report(session, today - timedelta(days=1),
                                 today + timedelta(days=1))
    (row,) = [r for r in report["inquiries"] if r["inquiry_id"] == str(iid)]
    assert row["human_lines"] == 2                    # overlap deduped
    assert row["same_article"] == 1 and row["qty_equal"] == 1
    assert row["human_only"] == 1                     # XYZ-999
    (both,) = [ln for ln in row["lines"] if ln["side"] == "beide"]
    assert both["price_dev_pct"] == pytest.approx(
        float((net - human_price) / human_price * 100), abs=0.01)
    assert row["price_dev_abs_mean_pct"] == pytest.approx(
        abs(both["price_dev_pct"]), abs=0.01)
    # the CSV states minutes: up to 59 s truncated (0.016 h) plus the
    # report's 2-decimal rounding — 0.02 failed at ~2.98 by float
    assert row["human_hours"] == pytest.approx(3.0, abs=0.025)
    assert row["system_hours"] is not None and row["system_hours"] >= 0
    assert str(iid) not in report["system_only_inquiries"]

    reasons = {u["reference"]: u["reason"] for u in report["unresolved"]}
    assert "nicht erkannt" in reasons["unbekannt-123"]
    assert "unbekannt" in reasons["00000000-0000-0000-0000-000000000000"]
    assert report["unresolved_lines"] == 2

    text_report = shadow.format_text(report)
    assert "Nicht zugeordnet" in text_report and "Definitionen" in text_report

    import openpyxl
    book = openpyxl.load_workbook(io.BytesIO(shadow.to_xlsx(report)))
    assert book.sheetnames == ["Übersicht", "Anfragen", "Positionen",
                               "Nicht zugeordnet", "Nur System"]


@db
def test_customer_and_date_resolve_only_when_unique(session, tmp_path):
    import openpyxl
    erp = f"K-{uuid.uuid4().hex[:6]}"
    customer = Customer(name=f"Installateur {erp}", erp_customer_no=erp)
    session.add(customer)
    session.flush()
    inquiry = create_inquiry(session, actor="worker:test",
                             sender_email=f"office@{erp.lower()}.example",
                             customer_id=customer.id)
    session.flush()
    day = inquiry.created_at.astimezone(VIENNA).date()

    book = openpyxl.Workbook()
    sheet = book.active
    sheet.append(["Kunde", "Datum", "Material", "Anzahl", "Preis",
                  "Angebotsdatum"])
    sheet.append([erp, day, "A-1", 2, 10.5, datetime.combine(
        day, datetime.min.time()).replace(hour=15)])
    sheet.append([f"Installateur {erp}".upper(), day, "A-2", 1, 3,
                  datetime.combine(day, datetime.min.time())])
    sheet.append(["Niemand GmbH", day, "A-3", 1, 3, day])
    path = tmp_path / "export.xlsx"
    book.save(path)
    result = shadow.import_file(session, path, {"article_no": "Material"})
    assert result.imported == 3 and not result.rejected
    lines = session.execute(select(ShadowQuoteLine).where(
        ShadowQuoteLine.import_run == result.import_run)
        .order_by(ShadowQuoteLine.row_no)).scalars().all()
    assert shadow.resolve(session, lines[0]) == (inquiry.id, None)
    assert shadow.resolve(session, lines[1]) == (inquiry.id, None)
    assert lines[1].sent_at_precision == "day"
    assert "unbekannt" in shadow.resolve(session, lines[2])[1]

    create_inquiry(session, actor="worker:test",
                   sender_email=f"zwei@{erp.lower()}.example",
                   customer_id=customer.id)
    session.flush()
    inquiry_id, reason = shadow.resolve(session, lines[0])
    assert inquiry_id is None and "mehrdeutig" in reason


@db
def test_cli_import_and_report(session, tmp_path, capsys):
    from scripts.shadow import main
    csv_path = _write_csv(tmp_path / f"{uuid.uuid4().hex}.csv", [
        ["Vorgang", "Artikelnr", "Menge", "EP", "Versendet am"],
        ["nirgends-1", "A-1", "1", "1,00", "01.01.2031 10:00"]])
    try:
        assert main(["import", str(csv_path)]) == 0
        assert "1 Zeile(n) importiert" in capsys.readouterr().out
        assert main(["import", str(csv_path)]) == 2          # twice
        out_xlsx = tmp_path / "out.xlsx"
        assert main(["report", "--from", "2031-01-01", "--to", "2031-01-01",
                     "--xlsx", str(out_xlsx)]) == 0
        printed = capsys.readouterr().out
        assert "nirgends-1" in printed and out_xlsx.exists()
    finally:
        session.execute(ShadowQuoteLine.__table__.delete().where(
            ShadowQuoteLine.source_filename == csv_path.name))
        session.commit()
