"""ERP handover file (P8): reviewer-auth CSV/XLSX per quote version,
German defaults (';' + ','), a configurable column spec, and unpriced
positions exported with EMPTY price cells plus the reason — never an
invented article, quantity or price. Pure formatting tests + DB-backed
API tests (auto-skip without a database)."""

import csv
import io
import json
import uuid
from decimal import Decimal

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app import export
from app.auth import SESSION_COOKIE, make_session_token
from app.config import settings
from app.main import app
from app.models import Customer, Position, PriceRule
from app.state_machine import S, create_inquiry, transition
from app.workers.matching import run_matching
from app.workers.pricing import run_pricing

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

REVIEWER = "chef@example.com"


def rows_of(body: bytes, delimiter=";"):
    return list(csv.reader(io.StringIO(body.decode("utf-8-sig")),
                           delimiter=delimiter))


def test_formatting_german_decimals_and_formula_guard():
    spec = export.load_spec("")
    body = export.to_csv([{
        "quote_no": "AN-1", "quote_version": 2, "customer_no": "10023",
        "line_no": 1, "article_no": "AK-1", "name": "=HYPERLINK(\"x\")",
        "quantity": Decimal("2.500"), "unit": "Stk",
        "unit_price": Decimal("1234.5"), "discount_pct": Decimal("12"),
        "line_total": Decimal("2715.9"), "flag": None}], spec)
    header, row = rows_of(body)
    assert header[:4] == ["Angebotsnr", "Version", "Kundennr", "Pos"]
    assert row[6] == "2,5" and row[8] == "1234,50" and row[9] == "12,00"
    assert row[5].startswith("'=")          # never a live formula in Excel
    assert body.startswith(b"\xef\xbb\xbf")  # BOM: Excel reads umlauts


def test_custom_spec_and_validation(tmp_path):
    path = tmp_path / "spec.json"
    path.write_text(json.dumps({
        "delimiter": ",", "decimal": ".",
        "columns": [{"header": "SKU", "field": "article_no"},
                    {"header": "Net", "field": "net_unit_price"}]}),
        encoding="utf-8")
    spec = export.load_spec(str(path))
    body = export.to_csv([{"article_no": "A", "net_unit_price":
                           Decimal("88")}], spec)
    assert rows_of(body, ",") == [["SKU", "Net"], ["A", "88.00"]]
    path.write_text(json.dumps({"columns": [{"field": "preis"}]}),
                    encoding="utf-8")
    with pytest.raises(export.ExportSpecError, match="preis"):
        export.load_spec(str(path))


def test_legacy_encoding_spells_missing_characters_and_flags_the_row():
    """Review find: with cp1252 configured (older ERP importers), one
    '≤' in an unpriced position's free text crashed the CSV export."""
    spec = json.loads(json.dumps(export.DEFAULT_SPEC))
    spec["encoding"] = "cp1252"
    rows = [{"line_no": 1, "name": "Temperatur ≤ 120 °C → Ventil č",
             "flag": "NICHT BEPREIST: Menge fehlt"},
            {"line_no": 2, "name": "Klappe Größe 3 – 5 €"},
            {"line_no": 3, "name": "−5 Grad"}]
    header, first, second, third = rows_of(
        export.to_csv(rows, spec).decode("cp1252").encode("utf-8"))
    record = dict(zip(header, first, strict=True))
    assert record["Bezeichnung"] == "Temperatur <= 120 °C -> Ventil c"
    assert record["Hinweis"] == ("NICHT BEPREIST: Menge fehlt | "
                                 + export.REPLACED_NOTE)
    # cp1252 has umlauts, the en dash and the euro sign: nothing replaced
    assert dict(zip(header, second, strict=True))["Bezeichnung"] == "Klappe Größe 3 – 5 €"
    assert dict(zip(header, second, strict=True))["Hinweis"] == ""
    # spelled BEFORE the formula guard: the minus sign became a '-'
    assert dict(zip(header, third, strict=True))["Bezeichnung"] == "'-5 Grad"
    spec["encoding"] = "ascii"
    body = export.to_csv([{"line_no": 1, "name": "Kugelhahn für Öl"}], spec)
    (_, row) = rows_of(body.decode("ascii").encode("utf-8"))
    assert row[5] == "Kugelhahn fuer Oel" and row[-1] == export.REPLACED_NOTE


def test_spec_encoding_and_headers_are_validated(tmp_path):
    path = tmp_path / "spec.json"
    for custom, message in (
            ({"encoding": "cp9999"}, "Zeichenkodierung"),
            ({"encoding": "rot13"}, "Zeichenkodierung"),
            ({"encoding": "iso-8859-1",
              "columns": [{"header": "Temp ≤", "field": "name"}]},
             "nicht darstellbar")):
        path.write_text(json.dumps(custom), encoding="utf-8")
        with pytest.raises(export.ExportSpecError, match=message):
            export.load_spec(str(path))


def test_example_spec_equals_the_builtin_default():
    import pathlib
    example = pathlib.Path(__file__).resolve().parent.parent / "config" \
        / "erp_export.example.json"
    spec = export.load_spec(str(example))
    assert spec["columns"] == export.DEFAULT_SPEC["columns"]


# ------------------------------------------------------------ DB-backed

@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(settings, "secret_key", "test-secret")
    monkeypatch.setattr(settings, "reviewer_emails", REVIEWER)
    monkeypatch.setattr(settings, "erp_export_config", "")
    import app.workers.queue as q
    monkeypatch.setattr(q, "enqueue", lambda *a, **k: None)
    c = TestClient(app)
    c.cookies.set(SESSION_COOKIE, make_session_token(REVIEWER))
    return c


def quoted_inquiry():
    session = SessionLocal()
    try:
        customer = Customer(name="Export-Test",
                            erp_customer_no=f"E{uuid.uuid4().hex[:6]}")
        session.add(customer)
        session.flush()
        session.add(PriceRule(name="Stamm", rule_type="customer_discount",
                              params={"discount_pct": 12},
                              customer_id=customer.id))
        inquiry = create_inquiry(
            session, actor="worker:test", customer_id=customer.id,
            sender_email=f"x@{uuid.uuid4().hex[:8]}-export.example")
        for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING):
            transition(session, inquiry, to, actor="worker:test")
        session.add_all([
            Position(inquiry_id=inquiry.id, line_no=1, quantity=5,
                     unit="Stk", product_family="absperrklappe",
                     specs={"dn": 100, "pn": 16, "werkstoff": "GGG40",
                            "anschluss": "wafer"}, confidence={}),
            # no quantity -> unpriced, reason in the flag column
            Position(inquiry_id=inquiry.id, line_no=2, quantity=None,
                     unit="Stk", product_family="absperrklappe",
                     free_text="Klappen DN80 nach Bedarf",
                     specs={"dn": 80, "pn": 16, "werkstoff": "GGG40",
                            "anschluss": "wafer"}, confidence={}),
        ])
        session.commit()
        return inquiry.id, customer.erp_customer_no
    finally:
        session.close()


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_csv_export_rows_and_unpriced_flag(client):
    iid, customer_no = quoted_inquiry()
    run_matching(str(iid))
    run_pricing(str(iid))
    response = client.get(f"/inquiries/{iid}/quote.csv")
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/csv")
    assert "attachment" in response.headers["content-disposition"]
    header, priced, unpriced = rows_of(response.content)
    record = dict(zip(header, priced, strict=True))
    assert record["Angebotsnr"] == f"AN-{iid.hex[:8].upper()}"
    assert record["Version"] == "1" and record["Kundennr"] == customer_no
    assert record["Artikelnummer"] == "AK-100-16-GGG40"
    assert record["Menge"] == "5" and record["Rabatt %"] == "12,00"
    assert record["Hinweis"] == ""
    gap = dict(zip(header, unpriced, strict=True))
    assert gap["Pos"] == "2"
    assert gap["Artikelnummer"] == ""               # no unconfirmed article
    assert gap["Einzelpreis netto"] == gap["Gesamt netto"] == ""
    assert gap["Menge"] == ""                       # never invented
    assert gap["Hinweis"] == "NICHT BEPREIST: Menge fehlt"
    assert gap["Bezeichnung"] == "Klappen DN80 nach Bedarf"


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_xlsx_export_native_numbers_and_version_choice(client):
    import openpyxl

    from app.review import override_line
    iid, _ = quoted_inquiry()
    run_matching(str(iid))
    run_pricing(str(iid))
    session = SessionLocal()
    try:
        from app.models import Quote, QuoteLine
        quote = session.execute(select(Quote).where(
            Quote.inquiry_id == iid)).scalars().one()
        line = session.execute(select(QuoteLine).where(
            QuoteLine.quote_id == quote.id)).scalars().first()
        override_line(session, line.id, "discount_pct", "20", REVIEWER)
        session.commit()
    finally:
        session.close()
    latest = client.get(f"/inquiries/{iid}/quote.xlsx")
    assert latest.status_code == 200
    sheet = openpyxl.load_workbook(io.BytesIO(latest.content)).active
    values = list(sheet.iter_rows(values_only=True))
    assert values[0][1] == "Version" and values[1][1] == 2
    assert float(values[1][9]) == 20.0              # native number cell
    first = client.get(f"/inquiries/{iid}/quote.csv?version=1")
    header, row, _ = rows_of(first.content)
    assert dict(zip(header, row, strict=True))["Rabatt %"] == "12,00"
    assert client.get(f"/inquiries/{iid}/quote.csv?version=9"
                      ).status_code == 404


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_export_requires_a_reviewer(client):
    iid, _ = quoted_inquiry()
    anonymous = TestClient(app)
    assert anonymous.get(f"/inquiries/{iid}/quote.csv").status_code == 401
    assert client.get(f"/inquiries/{uuid.uuid4()}/quote.csv"
                      ).status_code == 404


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_temperature_excluded_hits_are_named_not_kein_katalogtreffer(client):
    """A position whose only catalog hits the matcher EXCLUDED (T-max
    below the stated temperature) was reported to the ERP as 'kein
    Katalogtreffer' — false: hits exist, they are ruled out. The ERP
    Hinweis, the review bundle and the pricing event name it."""
    from app.models import InquiryEvent, MatchCandidate
    session = SessionLocal()
    try:
        inquiry = create_inquiry(
            session, actor="worker:test",
            sender_email=f"t@{uuid.uuid4().hex[:8]}-export.example")
        for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING):
            transition(session, inquiry, to, actor="worker:test")
        # seed Absperrklappen are rated T-max 120 °C
        session.add(Position(
            inquiry_id=inquiry.id, line_no=1, quantity=3, unit="Stk",
            product_family="absperrklappe", free_text="3 Klappen DN200 130 °C",
            specs={"dn": 200, "pn": 16, "werkstoff": "1.4408",
                   "temperatur": [None, 130]}, confidence={}))
        session.commit()
        iid = inquiry.id
    finally:
        session.close()
    run_matching(str(iid))
    run_pricing(str(iid))

    session = SessionLocal()
    try:
        (position,) = session.execute(select(Position).where(
            Position.inquiry_id == iid)).scalars().all()
        layers = {c.layer for c in session.execute(select(MatchCandidate)
                  .where(MatchCandidate.position_id == position.id))
                  .scalars()}
        assert layers == {"ausgeschlossen"}
        event = session.execute(select(InquiryEvent).where(
            InquiryEvent.inquiry_id == iid,
            InquiryEvent.to_state == "in_review")).scalars().one()
        assert [a["kind"] for a in event.detail["alerts"]] == [
            "candidates_excluded"]
    finally:
        session.close()

    header, row = rows_of(client.get(f"/inquiries/{iid}/quote.csv").content)
    record = dict(zip(header, row, strict=True))
    assert record["Hinweis"] == ("NICHT BEPREIST: Katalogtreffer "
                                 "ausgeschlossen (Temperatur)")
    bundle = client.get(f"/inquiries/{iid}/review").json()
    (alert,) = bundle["positions"][0]["pricing_alerts"]
    assert alert["kind"] == "candidates_excluded"


@pytest.mark.skipif(not DB, reason="no database reachable")
def test_csv_export_with_a_legacy_encoding_never_500s(client, tmp_path,
                                                      monkeypatch):
    spec = tmp_path / "erp.json"
    spec.write_text(json.dumps({"encoding": "cp1252"}), encoding="utf-8")
    monkeypatch.setattr(settings, "erp_export_config", str(spec))
    iid, _ = quoted_inquiry()
    session = SessionLocal()
    try:
        position = session.execute(select(Position).where(
            Position.inquiry_id == iid, Position.line_no == 2)).scalars().one()
        position.free_text = "Klappen DN80 Temperatur ≤ 120 °C"
        session.commit()
    finally:
        session.close()
    run_matching(str(iid))
    run_pricing(str(iid))
    response = client.get(f"/inquiries/{iid}/quote.csv")
    assert response.status_code == 200
    assert "charset=cp1252" in response.headers["content-type"]
    header, _, unpriced = rows_of(
        response.content.decode("cp1252").encode("utf-8"))
    gap = dict(zip(header, unpriced, strict=True))
    assert gap["Bezeichnung"] == "Klappen DN80 Temperatur <= 120 °C"
    assert gap["Hinweis"] == ("NICHT BEPREIST: Menge fehlt | "
                              "Sonderzeichen ersetzt")
