"""M1 capture completeness: CSV, .docx, legacy .xls, forwarded .eml and
the lying-extension cases. Fixtures are generated in the test (CSV,
docx, eml) or tiny committed files (the BIFF .xls — no writer in the
dependency set). Token presence, like test_parsing."""

import io
import pathlib
import uuid
import zipfile
from email.message import EmailMessage

import pytest

from app.parsing import (
    CELL_SEP,
    parse_attachment,
    parse_csv,
    parse_docx,
    parse_xls,
)

FIXTURES = pathlib.Path(__file__).resolve().parent / "fixtures" / "intake"

W = "http://schemas.openxmlformats.org/wordprocessingml/2006/main"


def make_docx(body_xml: str, footnotes_xml: str | None = None,
              doctype: bool = False) -> bytes:
    document = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        + ('<!DOCTYPE x [<!ENTITY a "aaaa">]>' if doctype else "")
        + f'<w:document xmlns:w="{W}"><w:body>{body_xml}'
          '<w:sectPr/></w:body></w:document>')
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("[Content_Types].xml", "<Types/>")
        archive.writestr("word/document.xml", document)
        if footnotes_xml is not None:
            archive.writestr(
                "word/footnotes.xml",
                f'<w:footnotes xmlns:w="{W}">{footnotes_xml}</w:footnotes>')
    return buffer.getvalue()


def p(text: str) -> str:
    return f"<w:p><w:r><w:t xml:space=\"preserve\">{text}</w:t></w:r></w:p>"


def row(*cells: str) -> str:
    return "<w:tr>" + "".join(f"<w:tc>{p(c)}</w:tc>" for c in cells) + "</w:tr>"


# ------------------------------------------------------------------- csv

def test_csv_semicolon_cp1252_with_decimal_commas():
    """The German Excel 'CSV (Trennzeichen-getrennt)' shape: cp1252,
    semicolons, decimal commas that outnumber the semicolons on a row."""
    raw = ("Pos;Menge;Artikel;Preis\r\n"
           "1;20;Kugelhähne DN25 Messing;1,5\r\n"
           "2;8,5;Absperrklappe DN50 PN16 GGG40;12,75\r\n").encode("cp1252")
    text = parse_csv(raw)
    lines = text.splitlines()
    assert lines[0] == CELL_SEP.join(["Pos", "Menge", "Artikel", "Preis"])
    assert lines[1] == CELL_SEP.join(
        ["1", "20", "Kugelhähne DN25 Messing", "1,5"])
    assert "8,5" in lines[2] and "GGG40" in lines[2]


def test_csv_comma_utf8_sig_and_tab_variants():
    bom = chr(0xFEFF)
    raw = bom + "Pos,Menge,Artikel\n1,3,\"Kugelhahn DN40, PN40\"\n"
    text = parse_csv(raw.encode("utf-8"))
    assert bom not in text
    assert text.splitlines()[1] == CELL_SEP.join(
        ["1", "3", "Kugelhahn DN40, PN40"])        # quoted comma survives

    tsv = b"Menge\tArtikel\n5\tSchieber DN100\n"
    assert parse_csv(tsv).splitlines()[1] == CELL_SEP.join(
        ["5", "Schieber DN100"])

    utf16 = "Menge;Artikel\n2;Klappe DN80 1.4408\n".encode("utf-16")
    assert "Klappe DN80 1.4408" in parse_csv(utf16)


def test_csv_routed_by_extension_even_with_excel_mime():
    """Windows labels .csv attachments application/vnd.ms-excel; the
    label used to win and sent the CSV into the BIFF reader."""
    raw = "Menge;Artikel\n4;Kugelhahn DN20\n".encode("cp1252")
    result = parse_attachment("bestellung.csv", "application/vnd.ms-excel",
                              raw)
    assert result.status == "parsed" and result.parser == "csv"
    assert "Kugelhahn DN20" in result.text


def test_csv_with_binary_content_fails_loudly():
    result = parse_attachment("kaputt.csv", "text/csv",
                              b"PK\x05\x06\x00\x00\x00binary\x00\x00")
    assert result.status == "failed"


def test_plain_text_attachment_is_read():
    result = parse_attachment("notiz.txt", "text/plain",
                              "3 Stück Kugelhahn DN15 für Heizung".encode(
                                  "cp1252"))
    assert result.status == "parsed" and "Stück Kugelhahn" in result.text


# ------------------------------------------------------------------ docx

def test_docx_paragraphs_and_tables_in_document_order():
    body = (p("Sehr geehrte Damen und Herren,")
            + p("bitte um Angebot für:")
            + "<w:tbl>" + row("Pos", "Menge", "Artikel")
            + row("1", "12 Stk", "Absperrklappe DN65 PN16")
            + "</w:tbl>"
            + '<w:p><w:r><w:t>Werkstoff</w:t></w:r><w:r><w:tab/>'
              '<w:t>V4A</w:t></w:r>'
              '<w:del><w:r><w:delText>GELÖSCHT</w:delText></w:r></w:del>'
              '</w:p>'
            + "<w:sdt><w:sdtContent>" + p("Liefertermin KW 34")
            + "</w:sdtContent></w:sdt>")
    footnotes = ('<w:footnote w:id="0">' + p("separator") + "</w:footnote>"
                 '<w:footnote w:id="1">' + p("alle Klappen mit Handhebel")
                 + "</w:footnote>")
    text = parse_docx(make_docx(body, footnotes))
    lines = text.splitlines()
    assert lines[0] == "Sehr geehrte Damen und Herren,"
    assert CELL_SEP.join(["1", "12 Stk", "Absperrklappe DN65 PN16"]) in lines
    assert text.index("bitte um Angebot") < text.index("Absperrklappe") \
        < text.index("Werkstoff\tV4A") < text.index("KW 34")
    assert "GELÖSCHT" not in text               # tracked deletion
    assert "alle Klappen mit Handhebel" in text
    assert "separator" not in text


def test_docx_nested_table_flattens_into_its_cell():
    inner = "<w:tbl>" + row("DN50", "PN16") + "</w:tbl>"
    body = ("<w:tbl><w:tr><w:tc>" + p("Klappe") + "</w:tc><w:tc>" + inner
            + "</w:tc></w:tr></w:tbl>")
    text = parse_docx(make_docx(body))
    assert text.splitlines() == [CELL_SEP.join(["Klappe", "DN50 PN16"])]


def test_docx_with_dtd_is_refused_by_the_safexml_gate():
    result = parse_attachment("brief.docx", "",
                              make_docx(p("x"), doctype=True))
    assert result.status == "failed" and "DOCTYPE" in result.error


def test_docx_oversized_part_is_refused(monkeypatch):
    import app.parsing as parsing_mod
    monkeypatch.setattr(parsing_mod, "DOCX_MAX_XML_BYTES", 200)
    result = parse_attachment("gross.docx", "",
                              make_docx(p("x" * 5000)))
    assert result.status == "failed" and "exceeds" in result.error


def test_docx_entry_count_cap(monkeypatch):
    import app.parsing as parsing_mod
    monkeypatch.setattr(parsing_mod, "DOCX_MAX_ENTRIES", 1)
    result = parse_attachment("viele.docx", "", make_docx(p("x")))
    assert result.status == "failed" and "entries" in result.error


def test_doc_renamed_to_docx_is_unsupported_not_garbage():
    ole2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 64
    result = parse_attachment("alt.docx", "", ole2)
    assert result.status == "unsupported" and result.error


# ------------------------------------------------------------------- xls

def test_legacy_xls_reads_values_dates_and_sheets():
    payload = (FIXTURES / "bedarf_legacy.xls").read_bytes()
    text = parse_xls(payload)
    lines = text.splitlines()
    assert lines[0] == "## Blatt: Bedarf"
    assert CELL_SEP.join(["1", "20", "Absperrklappe DN50 PN16", "GGG40"]) \
        in lines                                  # 20, never "20.0"
    assert CELL_SEP.join(["2", "8.5", "Kugelhähne DN25 Innengewinde",
                          "1.4408"]) in lines
    assert CELL_SEP.join(["Liefertermin", "2026-07-31 00:00:00"]) in lines
    assert "## Blatt: Hinweise" in lines and "Fußnote: alles V4A" in text


def test_xls_router_and_magic_byte_corrections():
    payload = (FIXTURES / "bedarf_legacy.xls").read_bytes()
    result = parse_attachment("bedarf.xls", "application/vnd.ms-excel",
                              payload)
    assert result.status == "parsed" and result.parser == "xlrd"
    # a real BIFF file mislabeled .xlsx still reads
    result = parse_attachment("bedarf.xlsx", "", payload)
    assert result.parser == "xlrd" and "GGG40" in result.text

    # a renamed xlsx sent as .xls reads through openpyxl
    from openpyxl import Workbook
    wb = Workbook()
    wb.active.append(["Menge", "Artikel"])
    wb.active.append([7, "Kugelhahn DN32"])
    buffer = io.BytesIO()
    wb.save(buffer)
    result = parse_attachment("export.xls", "application/vnd.ms-excel",
                              buffer.getvalue())
    assert result.parser == "openpyxl" and "Kugelhahn DN32" in result.text


def test_erp_xls_exports_that_are_text_or_html():
    tsv = "Menge\tArtikel\n6\tAbsperrklappe DN100\n".encode("cp1252")
    result = parse_attachment("sap_export.xls", "application/vnd.ms-excel",
                              tsv)
    assert result.status == "parsed" and result.parser == "csv"
    assert CELL_SEP.join(["6", "Absperrklappe DN100"]) in result.text

    html = (b"<html><body><table><tr><th>Menge</th><th>Artikel</th></tr>"
            b"<tr><td>9</td><td>Kugelh&auml;hne DN50</td></tr>"
            b"</table></body></html>")
    result = parse_attachment("erp.xls", "", html)
    assert result.status == "parsed" and result.parser == "html"
    assert CELL_SEP.join(["9", "Kugelhähne DN50"]) in result.text.splitlines()


def test_corrupt_xls_fails_contained():
    ole2 = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600
    result = parse_attachment("kaputt.xls", "", ole2)
    assert result.status == "failed" and result.error


# ------------------------------------------------------------------- eml

def _forwarded_message() -> EmailMessage:
    inner = EmailMessage()
    inner["From"] = "Hans Pichler <h.pichler@bauhaus.example>"
    inner["To"] = "verkauf@grosshandel.example"
    inner["Subject"] = "Anfrage BV Süd"
    inner["Message-ID"] = f"<{uuid.uuid4()}@bauhaus.example>"
    inner.set_content("Bitte anbieten: 4 Stk Absperrklappe DN80 PN16.")
    inner.add_attachment("Menge;Artikel\n4;Klappe DN80\n".encode("cp1252"),
                         maintype="text", subtype="csv",
                         filename="liste.csv")
    inner.add_attachment(b"\x00\x01", maintype="application",
                         subtype="msword", filename="alt.doc")
    return inner


def _forwarded_mail() -> bytes:
    return _forwarded_message().as_bytes()


def test_forwarded_eml_attachment_reads_headers_body_and_attachments():
    result = parse_attachment("Anfrage.eml", "message/rfc822",
                              _forwarded_mail())
    assert result.status == "parsed" and result.parser == "eml"
    assert "Von: Hans Pichler <h.pichler@bauhaus.example>" in result.text
    assert "4 Stk Absperrklappe DN80" in result.text
    assert "--- Anhang: liste.csv ---" in result.text
    assert "Klappe DN80" in result.text
    # nested unsupported content is stated, never dropped
    assert "--- Anhang NICHT lesbar: alt.doc" in result.text


def test_forward_as_attachment_via_intake_mime_route():
    """Outlook 'als Anlage weiterleiten': parse_eml hands the nested
    message over as bytes with mime message/rfc822 and often no name."""
    from app.intake import parse_eml

    outer = EmailMessage()
    outer["From"] = "innendienst@grosshandel.example"
    outer["Subject"] = "WG: Anfrage BV Süd"
    outer.set_content("siehe Anhang")
    outer.add_attachment(_forwarded_message())
    mail = parse_eml(outer.as_bytes())
    ((name, mime, payload),) = mail.attachments
    assert mime == "message/rfc822"
    result = parse_attachment(name, mime, payload)
    assert result.status == "parsed" and "h.pichler@bauhaus.example" in \
        result.text


@pytest.mark.parametrize("name", ["liste.csv", "brief.docx", "alt.xls"])
def test_new_formats_never_raise_on_garbage(name):
    for payload in (b"", b"\xff" * 10, b"PK\x03\x04garbage"):
        result = parse_attachment(name, "", payload)
        assert result.status in ("parsed", "failed", "unsupported")
