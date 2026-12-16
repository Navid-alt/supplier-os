"""Parser guarantees: every value a golden artifact contains must survive
into the parsed text (token presence, not byte equality — the canonical
parsed.txt files are regenerated FROM these parsers, so byte-asserting
would be circular). OCR tests skip where Tesseract isn't installed — the
container is the authoritative environment."""

import io
import json
import pathlib
import shutil

import pytest

from app.parsing import parse_attachment, parse_pdf, parse_xlsx

CASES = pathlib.Path(__file__).resolve().parent.parent / "evals" / "golden_cases"
HAS_TESSERACT = shutil.which("tesseract") is not None
needs_ocr = pytest.mark.skipif(not HAS_TESSERACT, reason="no tesseract")


def make_xlsx(rows, merges=()):
    from openpyxl import Workbook
    wb = Workbook()
    ws = wb.active
    for row in rows:
        ws.append(row)
    for m in merges:
        ws.merge_cells(m)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------ xlsx

def test_xlsx_preserves_values_order_and_garbage():
    payload = make_xlsx([
        ["Bedarfsliste", None, None],
        [],
        ["Pos", "Menge", "Artikel"],
        [1, 20, "Absperrklappe DN50"],
        [None, None, "Zwischensumme"],
        [2, "1.000", "Dichtung"],
    ], merges=["A1:C1"])
    text = parse_xlsx(payload)
    lines = text.splitlines()
    assert "Bedarfsliste" in lines[0]
    for token in ("Pos", "Menge", "20", "Absperrklappe DN50",
                  "Zwischensumme", "1.000"):
        assert token in text, token
    # row order preserved: header before data before garbage row
    assert (text.index("Pos") < text.index("Absperrklappe DN50")
            < text.index("Zwischensumme"))


def test_golden_excel_artifacts_carry_every_labeled_value():
    for case in ("excel_hostile_grid", "excel_hostile_footnotes"):
        payload = (CASES / case / "input.xlsx").read_bytes()
        text = parse_xlsx(payload)
        spec = json.loads((CASES / case / "case.json").read_text("utf-8"))
        for pos in spec["ground_truth"]["positions"]:
            assert pos["quantity"][0] in text, (case, "quantity")
            for field in ("dn", "pn"):
                if field in pos["specs"]:
                    assert str(pos["specs"][field]) in text, (case, field)
        # the footnote that carries the werkstoff must survive
        if case == "excel_hostile_footnotes":
            assert "V4A" in text and "KW 38" in text


# ------------------------------------------------------------------- pdf

def test_golden_native_pdf_text_layer():
    payload = (CASES / "pdf_native_bestellung" / "input.pdf").read_bytes()
    text, parser = parse_pdf(payload)
    assert parser == "pdfplumber"
    for token in ("Kugelhahn", "DN20", "DN25", "PN40", "1.4408",
                  "KW 41", "6 Stk", "Außengewinde"):
        assert token in text, token


@needs_ocr
def test_pdf_without_text_layer_falls_back_to_ocr():
    """A PDF whose text layer is empty (scan-style) must route through the
    OCR path. Routing is what's under test here; OCR reading quality is
    covered by the image test below."""
    import pypdfium2

    pdf = pypdfium2.PdfDocument.new()
    pdf.new_page(595, 842)  # one blank page, zero text layer
    buf = io.BytesIO()
    pdf.save(buf)
    text, parser = parse_pdf(buf.getvalue())
    assert parser == "ocr"


@needs_ocr
def test_image_ocr_reads_clean_print():
    from PIL import Image, ImageDraw, ImageFont

    img = Image.new("RGB", (1400, 260), "white")
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=64)
    draw.text((40, 80), "3x Kugelhahn DN40 PN16", fill="black", font=font)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    result = parse_attachment("zettel.png", "image/png", buf.getvalue())
    assert result.status == "parsed" and result.parser == "ocr"
    compact = result.text.replace(" ", "")
    assert "Kugelhahn" in result.text and "DN40" in compact


# ---------------------------------------------------------------- router

def test_unsupported_formats_flagged_not_crashed():
    # recognized content formats: unsupported WITH an error (-> stated to
    # extraction as 'Anhang NICHT lesbar'); unknown junk stays quiet
    for name, mime in (("brief.doc", ""), ("mail.msg", ""),
                       ("paket.zip", "application/zip")):
        result = parse_attachment(name, mime, b"\x00\x01")
        assert result.status == "unsupported", name
        assert result.error and "nicht unterstützt" in result.error, name
    junk = parse_attachment("unbekannt.bin", "application/octet-stream",
                            b"\x00\x01")
    assert junk.status == "unsupported" and junk.error is None
    # .xls/.docx are supported since 2026-09-25: garbage now FAILS loudly
    for name, mime in (("liste.xls", "application/vnd.ms-excel"),
                       ("brief.docx", "")):
        result = parse_attachment(name, mime, b"\x00\x01")
        assert result.status == "failed" and result.error, name


def test_corrupt_file_fails_contained():
    result = parse_attachment("kaputt.xlsx", "", b"not a real xlsx")
    assert result.status == "failed"
    assert result.error


def test_router_recognizes_by_mime_when_extension_lies():
    payload = make_xlsx([["Menge", "Artikel"], [5, "Kugelhahn DN25"]])
    result = parse_attachment(
        "anhang", "application/vnd.openxmlformats-officedocument"
        ".spreadsheetml.sheet", payload)
    assert result.status == "parsed" and "Kugelhahn DN25" in result.text


def test_mixed_pdf_one_native_page_does_not_suppress_ocr(monkeypatch):
    """A one-page native cover letter in front of nine scanned LV pages
    satisfied the old document-AVERAGE gate: pdfplumber path, every
    scanned page silently dropped. The decision is per page now."""
    import app.parsing as parsing_mod

    dense = "Sehr geehrte Damen und Herren, " * 20   # rich native page
    monkeypatch.setattr(parsing_mod, "_pdf_text_layer",
                        lambda payload: ([dense, "", "", ""], 4))
    monkeypatch.setattr(parsing_mod, "_pdf_ocr",
                        lambda payload: "OCR-TEXT DN50 PN16")
    text, parser = parsing_mod.parse_pdf(b"%PDF-fake")
    assert parser == "ocr"
    assert "OCR-TEXT" in text

    # an all-native document still takes the cheap path
    monkeypatch.setattr(parsing_mod, "_pdf_text_layer",
                        lambda payload: ([dense, dense], 2))
    text, parser = parsing_mod.parse_pdf(b"%PDF-fake")
    assert parser == "pdfplumber"
    assert text == dense + chr(10)*2 + dense


def test_multipage_tiff_reads_every_frame(monkeypatch, tmp_path):
    """PIL opens frame 0 of a multi-page TIFF (the classic fax shape):
    pages 2..n of a faxed inquiry were never OCR'd, silently."""
    import io as _io
    import sys
    import types

    from PIL import Image

    import app.parsing as parsing_mod

    frames = [Image.new("L", (60, 40), color=value) for value in (0, 128, 255)]
    buffer = _io.BytesIO()
    frames[0].save(buffer, format="TIFF", save_all=True,
                   append_images=frames[1:])

    calls = []
    fake = types.SimpleNamespace(
        image_to_string=lambda img, lang=None: calls.append(1) or "seite ")
    monkeypatch.setitem(sys.modules, "pytesseract", fake)
    text = parsing_mod.parse_image(buffer.getvalue())
    assert len(calls) == 3
    assert text.count("seite") == 3


def test_uncached_formula_cells_surface_instead_of_vanishing():
    """data_only=True reads a formula cell with no cached result as
    None: real Excel caches on save, but ERP-exported sheets often do
    not, and a quantity column full of formulas silently became empty
    text. The formula string is the honest fallback."""
    import io as _io

    from openpyxl import Workbook

    from app.parsing import parse_xlsx

    wb = Workbook()
    ws = wb.active
    ws.append(["Pos", "Menge", "Artikel"])
    ws["A2"] = 1
    ws["B2"] = "=10*2"                      # no cached value
    ws["C2"] = "Kugelhahn DN25"
    buffer = _io.BytesIO()
    wb.save(buffer)

    text = parse_xlsx(buffer.getvalue())
    assert "=10*2" in text                  # surfaced, not swallowed
    assert "Kugelhahn DN25" in text
