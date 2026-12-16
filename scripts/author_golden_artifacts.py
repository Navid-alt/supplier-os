"""Generate the binary golden-case artifacts that can be produced honestly
in code: the two hostile Excel files (real .xlsx, real merged cells and
garbage rows) and the native-PDF inquiry (ERP-style output — synthetic IS
faithful here). Idempotent — regenerates in place.

The scan and photo artifacts are deliberately NOT generated: synthetic
renders are pixel-perfect and would test nothing. Real samples are added
manually (see evals/golden_cases/README.md).
"""

import pathlib

from openpyxl import Workbook
from openpyxl.styles import Font

CASES = pathlib.Path(__file__).resolve().parent.parent / "evals" / "golden_cases"


def excel_hostile_grid():
    wb = Workbook()
    ws = wb.active
    ws.title = "Bedarf"
    ws.merge_cells("A1:F1")
    ws["A1"] = "Bedarfsliste BV Halle Nord — Abschnitt TGA"
    ws["A1"].font = Font(bold=True, size=14)
    ws.merge_cells("A2:F2")
    ws["A2"] = "Erstellt: Fr. Aigner"
    ws.append([])
    ws.append(["Pos", "Menge", "Artikel", "DN", "PN", "Werkstoff"])
    ws.append([1, 20, "Absperrklappe", 50, 16, "1.4408"])
    ws.append([2, 8, "Absperrklappe", 80, 16, "1.4408"])
    ws.append([None, None, "Zwischensumme", None, None, None])
    ws.append([3, 12, "Absperrklappe", 65, 10, "GGG40"])
    ws.append([])
    ws.merge_cells("A10:F10")
    ws["A10"] = "Hinweis: Preise bitte netto zzgl. Fracht"
    wb.save(CASES / "excel_hostile_grid" / "input.xlsx")


def excel_hostile_footnotes():
    wb = Workbook()
    ws = wb.active
    ws.title = "Anfrage"
    ws["A1"] = "Anfrage 2026-114"
    ws["A1"].font = Font(bold=True)
    ws["A2"] = "Objekt: Pumpwerk Süd"
    ws.append([])
    ws.append(["Menge", "Bezeichnung"])
    ws.append(["6 Stck.", "Absperrklappe DN125 PN16 Zwischenflansch *"])
    ws.append(["4 Stck.", "Absperrklappe DN150 PN16 Zwischenflansch *"])
    ws.append([])
    ws.append(["* alle Positionen in V4A ausführen"])
    ws.append(["Lieferung KW 38"])
    wb.save(CASES / "excel_hostile_footnotes" / "input.xlsx")


def pdf_native_bestellung():
    """Minimal valid one-page PDF, no dependencies: Helvetica text lines in
    WinAnsi encoding (umlauts included). pdfplumber reads it fine."""
    lines = (CASES / "pdf_native_bestellung" / "parsed.txt").read_text(
        encoding="utf-8").splitlines()
    parts = ["BT /F1 11 Tf 50 790 Td 16 TL"]
    for line in lines:
        text = (line.replace("\\", r"\\").replace("(", r"\(")
                .replace(")", r"\)"))
        parts.append(f"({text}) Tj T*")
    parts.append("ET")
    stream = "\n".join(parts).encode("cp1252")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        (b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] "
         b"/Resources << /Font << /F1 4 0 R >> >> /Contents 5 0 R >>"),
        (b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica "
         b"/Encoding /WinAnsiEncoding >>"),
        b"<< /Length %d >>\nstream\n%s\nendstream" % (len(stream), stream),
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n%s\nendobj\n" % (i, body)
    xref_at = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += (b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n"
            % (len(objects) + 1, xref_at))
    (CASES / "pdf_native_bestellung" / "input.pdf").write_bytes(bytes(out))


if __name__ == "__main__":
    excel_hostile_grid()
    excel_hostile_footnotes()
    pdf_native_bestellung()
    print("artifacts written: 2x xlsx, 1x pdf "
          "(scan + photo remain real-sample pending)")
