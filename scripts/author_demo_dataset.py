"""Author the demo data set (demo/): the 12 storyline inquiries, the
customer history and the prepared customer replies as complete .eml files
with their attachments (hostile Excel, native PDF, photographed note).

    python -m scripts.author_demo_dataset              # both editions
    python -m scripts.author_demo_dataset --lang en    # English only

Two editions of the SAME twelve stories: German (demo/inquiries, …) and,
since 2026-09-27, English (demo/en/inquiries, …) — same senders,
customers, dates, article numbers, quantities, DN/PN/materials and
prices; bodies, subjects and attachments in natural business English.
Story 10 mirrors: the German set's English inquiry (Nordic Process) is a
GERMAN inquiry in the English set, so the language-detection scene keeps
its contrast. Message-IDs differ per edition (demo-01… vs demo-en-01…).

Everything is synthetic: fictional companies, people and addresses, mail
domains under example.at / example.de / example.com only. The files are
committed and are the source of truth — the recorded LLM answers
(demo/recordings) are keyed by the exact text these files produce, so a
regenerated file with different wording needs a new live recording run
(docs/DEMO.md). Output is byte-stable: fixed Date headers, Message-IDs
and MIME boundaries, reportlab in invariant mode, fixed zip timestamps in
the xlsx, a seeded noise pattern in the photo.

The photo is rendered with the Windows font Segoe Print Bold (a
handwritten look that Tesseract still reads cleanly); regenerating on a
machine without it falls back to DejaVu Sans, which changes the OCR text
and therefore needs a new recording.
"""

import argparse
import io
import pathlib
import random
import zipfile
from email.message import EmailMessage
from email.policy import SMTP

DEMO = pathlib.Path(__file__).resolve().parent.parent / "demo"
ROOT = DEMO                       # the German edition's root (compat)
LANGUAGES = ("de", "en")
OWN = "angebote@alpenarmatur.example.at"
OWN_NAME = "Alpenarmatur Handels GmbH (DEMO)"


def root_for(lang: str) -> pathlib.Path:
    if lang not in LANGUAGES:
        raise ValueError(f"unknown edition {lang!r}")
    return DEMO if lang == "de" else DEMO / lang


def _pick(lang: str, de, en):
    return de if lang == "de" else en


# ------------------------------------------------------------ attachments

def _fixed_zip(payload: bytes) -> bytes:
    """Rewrite an xlsx with fixed member timestamps (byte-stable)."""
    import re
    source = zipfile.ZipFile(io.BytesIO(payload))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for info in source.infolist():
            data = source.read(info.filename)
            if info.filename == "docProps/core.xml":
                # openpyxl stamps 'modified' with the wall clock on save
                data = re.sub(
                    rb"(<dcterms:(?:created|modified)[^>]*>)[^<]*(<)",
                    rb"\g<1>2026-09-22T09:00:00Z\g<2>", data)
            fixed = zipfile.ZipInfo(info.filename,
                                    date_time=(2026, 9, 22, 9, 0, 0))
            fixed.compress_type = zipfile.ZIP_DEFLATED
            target.writestr(fixed, data)
    return out.getvalue()


EXCEL_TEXTS = {
    "de": {
        "sheet": "Materialanfrage",
        "title": "Kessler Gebäudetechnik GmbH – Materialanfrage",
        "project": "Projekt: Neubau Logistikhalle West, BA 2 – Gewerk HLS",
        "stand": "Stand 22.09.2026 · Bearbeiter: J. Kessler · Rev. B",
        "header": ["Pos.", "Anz.", "ME", "Bezeichnung", "NW", "Druckstufe",
                   "Werkstoff*", "Bemerkung"],
        "unit": "St",
        "klappe": "Absperrklappe Zw.-Fl.",
        "placeholder": "s. u.",
        "remarks": ["Heizung Vorlauf", "Heizung Rücklauf", "Kälte"],
        "subtotal": "Zwischensumme Klappen: 16 St",
        "kugelhahn": "Kugelhahn",
        "thread": "IG/IG",
        "footnote": ("* Werkstoff Klappen (Pos. 1–3): Gehäuse GGG40, "
                     "Scheibe Edelstahl"),
        "delivery": "Liefertermin: KW 45/2026",
        "terms": "Anlieferung Mo–Fr 7–15 Uhr, Preise bitte netto frei Baustelle.",
    },
    "en": {
        "sheet": "Material request",
        "title": "Kessler Gebäudetechnik GmbH – Material request",
        "project": "Project: New Logistics Hall West, phase 2 – HVAC",
        "stand": "As of 22/09/2026 · Prepared by: J. Kessler · Rev. B",
        "header": ["Item", "Qty", "Unit", "Description", "Size",
                   "Pressure rating", "Material*", "Remark"],
        "unit": "pcs",
        "klappe": "Butterfly valve wafer type",
        "placeholder": "see below",
        "remarks": ["Heating flow", "Heating return", "Chilled water"],
        "subtotal": "Subtotal butterfly valves: 16 pcs",
        "kugelhahn": "Ball valve",
        "thread": "F/F",
        "footnote": ("* Material butterfly valves (items 1–3): body GGG40, "
                     "disc stainless steel"),
        "delivery": "Delivery date: CW 45/2026",
        "terms": ("Deliveries Mon–Fri 7 am – 3 pm, prices net, delivered "
                  "to site please."),
    },
}


def excel_kessler(lang: str = "de") -> bytes:
    """A real-world hostile sheet: merged title rows, placeholder cells
    ("s. u." / "see below"), inch sizes, a subtotal row, the material
    only in a footnote, a collective delivery date below the table."""
    from datetime import datetime, timezone

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font

    t = EXCEL_TEXTS[lang]
    wb = Workbook()
    wb.properties.creator = "J. Kessler"
    wb.properties.created = datetime(2026, 9, 22, 9, 0, 0, tzinfo=timezone.utc)
    wb.properties.modified = datetime(2026, 9, 22, 9, 0, 0, tzinfo=timezone.utc)
    ws = wb.active
    ws.title = t["sheet"]
    ws.merge_cells("A1:H1")
    ws["A1"] = t["title"]
    ws["A1"].font = Font(bold=True, size=14)
    ws.merge_cells("A2:H2")
    ws["A2"] = t["project"]
    ws.merge_cells("A3:H3")
    ws["A3"] = t["stand"]
    ws.append([])
    ws.append(t["header"])
    for cell in ws[5]:
        cell.font = Font(bold=True)
    ws.append([1, 6, t["unit"], t["klappe"], "DN 50", "PN16",
               t["placeholder"], t["remarks"][0]])
    ws.append([2, 6, t["unit"], t["klappe"], "DN 65", "PN16",
               t["placeholder"], t["remarks"][1]])
    ws.append([3, 4, t["unit"], t["klappe"], "DN 80", "PN16",
               t["placeholder"], t["remarks"][2]])
    ws.merge_cells("A9:H9")
    ws["A9"] = t["subtotal"]
    ws["A9"].alignment = Alignment(horizontal="right")
    ws.append([4, 12, t["unit"], t["kugelhahn"], '3/4"', "PN 40", "1.4408",
               t["thread"]])
    ws.append([5, 8, t["unit"], t["kugelhahn"], '1 1/4"', "PN 40", "1.4408",
               t["thread"]])
    ws.append([])
    ws.merge_cells("A13:H13")
    ws["A13"] = t["footnote"]
    ws.merge_cells("A14:H14")
    ws["A14"] = t["delivery"]
    ws.merge_cells("A15:H15")
    ws["A15"] = t["terms"]
    for column, width in zip("ABCDEFGH", (6, 6, 5, 26, 9, 11, 12, 18), strict=True):
        ws.column_dimensions[column].width = width
    buffer = io.BytesIO()
    wb.save(buffer)
    return _fixed_zip(buffer.getvalue())


def _pdf(build) -> bytes:
    from reportlab.lib.pagesizes import A4
    from reportlab.pdfgen import canvas

    buffer = io.BytesIO()
    pdf = canvas.Canvas(buffer, pagesize=A4, invariant=1)
    build(pdf)
    pdf.save()
    return buffer.getvalue()


BRANDL_TEXTS = {
    "de": {
        "title": "LV-Auszug Heizzentrale Schulzentrum Nord",
        "firm": "Ingenieurbüro Brandl & Partner",
        "tagline": "Technische Gebäudeausrüstung · Planung und Bauaufsicht",
        "section": "Leistungsgruppe 01 – Armaturen, Stand 23.09.2026",
        "rows": [
            ("01.001", "4 Stk",
             ["Absperrklappe, Zwischenflanschausführung, DN125, PN16,",
              "Gehäuse EN-GJS-400-15, Heizungsvorlauf,",
              "Betriebstemperatur max. 90 °C"]),
            ("01.002", "2 Stk",
             ["Absperrklappe, Zwischenflanschausführung, DN100, PN16,",
              "Gehäuse und Scheibe Edelstahl 1.4408,",
              "Heißwasser 140 °C"]),
            ("01.003", "6 Stk",
             ["Absperrklappe, Zwischenflanschausführung, DN80, PN10,",
              "Gehäuse EN-GJS-400-15, Rücklauf,",
              "Betriebstemperatur max. 70 °C"]),
        ],
        "columns": ("Pos.", "Menge", "Beschreibung"),
        "footer": ("Fabrikat: nach Wahl des Bieters, gleichwertig. "
                   "Angebot bitte netto."),
        "contact": "Rückfragen: DI Lukas Brandl, l.brandl@ib-brandl.example.at",
    },
    "en": {
        "title": "BoQ excerpt – Heating plant Schulzentrum Nord",
        "firm": "Ingenieurbüro Brandl & Partner",
        "tagline": ("Building services engineering · design and site "
                    "supervision"),
        "section": "Section 01 – Valves, as of 23/09/2026",
        "rows": [
            ("01.001", "4 pcs",
             ["Butterfly valve, wafer type, DN125, PN16,",
              "body EN-GJS-400-15, heating flow,",
              "operating temperature max. 90 °C"]),
            ("01.002", "2 pcs",
             ["Butterfly valve, wafer type, DN100, PN16,",
              "body and disc stainless steel 1.4408,",
              "hot water 140 °C"]),
            ("01.003", "6 pcs",
             ["Butterfly valve, wafer type, DN80, PN10,",
              "body EN-GJS-400-15, return,",
              "operating temperature max. 70 °C"]),
        ],
        "columns": ("Item", "Qty", "Description"),
        "footer": ("Make: bidder's choice, or equivalent. "
                   "Please quote net prices."),
        "contact": "Queries: DI Lukas Brandl, l.brandl@ib-brandl.example.at",
    },
}


def pdf_brandl(lang: str = "de") -> bytes:
    """A planner's LV excerpt, native text layer (ERP/AVA output)."""
    t = BRANDL_TEXTS[lang]

    def build(pdf):
        pdf.setTitle(t["title"])
        y = 790
        pdf.setFont("Helvetica-Bold", 13)
        pdf.drawString(50, y, t["firm"])
        pdf.setFont("Helvetica", 9)
        pdf.drawString(50, y - 14, t["tagline"])
        y -= 50
        pdf.setFont("Helvetica-Bold", 12)
        pdf.drawString(50, y, t["title"])
        pdf.setFont("Helvetica", 10)
        pdf.drawString(50, y - 15, t["section"])
        y -= 45
        pdf.setFont("Helvetica-Bold", 10)
        pdf.drawString(50, y, t["columns"][0])
        pdf.drawString(110, y, t["columns"][1])
        pdf.drawString(170, y, t["columns"][2])
        pdf.line(50, y - 4, 545, y - 4)
        y -= 20
        pdf.setFont("Helvetica", 10)
        for number, quantity, lines in t["rows"]:
            pdf.drawString(50, y, number)
            pdf.drawString(110, y, quantity)
            for line in lines:
                pdf.drawString(170, y, line)
                y -= 14
            y -= 10
        y -= 10
        pdf.drawString(50, y, t["footer"])
        pdf.drawString(50, y - 14, t["contact"])
    return _pdf(build)


LEITNER_TEXTS = {
    "de": {
        "title": "Bestellung B-2026-118",
        "firm": "Leitner Heizungsbau GmbH",
        "project": "Projekt: Sanierung Heizhaus Nord",
        "intro": "Wir bestellen gemäß Ihrem Angebot:",
        "lines": ["8 Stk Kugelhahn DN20 PN40, 1.4408, Innengewinde",
                  "4 Stk Absperrklappe DN125 PN16, GGG40, Zwischenflansch"],
        "terms": "Lieferung frei Baustelle. Zahlung 30 Tage netto.",
        "signature": "Andrea Leitner, Einkauf",
    },
    "en": {
        "title": "Purchase order B-2026-118",
        "firm": "Leitner Heizungsbau GmbH",
        "project": "Project: Refurbishment Heating Plant North",
        "intro": "We hereby order as per your quotation:",
        "lines": ["8 pcs ball valve DN20 PN40, 1.4408, female thread",
                  "4 pcs butterfly valve DN125 PN16, GGG40, wafer type"],
        "terms": "Delivery to site. Payment 30 days net.",
        "signature": "Andrea Leitner, Purchasing",
    },
}


def pdf_bestellung_leitner(lang: str = "de") -> bytes:
    t = LEITNER_TEXTS[lang]

    def build(pdf):
        pdf.setTitle(t["title"])
        pdf.setFont("Helvetica-Bold", 13)
        pdf.drawString(50, 790, t["firm"])
        pdf.setFont("Helvetica-Bold", 12)
        pdf.drawString(50, 750, t["title"])
        pdf.setFont("Helvetica", 10)
        pdf.drawString(50, 730, t["project"])
        pdf.drawString(50, 710, t["intro"])
        pdf.drawString(70, 692, t["lines"][0])
        pdf.drawString(70, 676, t["lines"][1])
        pdf.drawString(50, 650, t["terms"])
        pdf.drawString(50, 620, t["signature"])
    return _pdf(build)


PHOTO_LINES = {
    "de": (
        ("Materialliste  BV Volksschule Au", 1.15),
        ("Heizraum / Verteiler", 1.0),
        ("", 1.0),
        ("8 Stk  Kugelhahn DN20 PN40", 1.0),
        ("        Edelstahl, IG", 1.0),
        ("4 Stk  Kugelhahn DN32 PN40", 1.0),
        ("        Edelstahl, IG", 1.0),
        ("2 Stk  Absperrklappe DN65 PN16", 1.0),
        ("", 1.0),
        ("dringend!  - Moser", 1.0),
    ),
    "en": (
        ("Materials  Au primary school", 1.15),
        ("Boiler room / manifold", 1.0),
        ("", 1.0),
        ("8 pcs  ball valve DN20 PN40", 1.0),
        ("        stainless steel, female", 1.0),
        ("4 pcs  ball valve DN32 PN40", 1.0),
        ("        stainless steel, female", 1.0),
        ("2 pcs  butterfly valve DN65 PN16", 1.0),
        ("", 1.0),
        ("urgent!  - Moser", 1.0),
    ),
}


def _photo_font(size: int):
    from PIL import ImageFont
    for candidate in ("C:/Windows/Fonts/segoeprb.ttf", "segoeprb.ttf",
                      "DejaVuSans.ttf"):
        try:
            return ImageFont.truetype(candidate, size)
        except OSError:
            continue
    return ImageFont.load_default()


def photo_moser(lang: str = "de") -> bytes:
    """A fitter's handwritten list, photographed on the site desk:
    notepad lines, slight rotation, sensor noise, a little blur."""
    from PIL import Image, ImageDraw, ImageFilter

    rnd = random.Random(7)
    width, height = 1400, 1500
    paper = Image.new("RGB", (width, height), (244, 241, 230))
    draw = ImageDraw.Draw(paper)
    for y in range(160, height - 80, 110):
        draw.line([(60, y + 70), (width - 60, y + 70)],
                  fill=(196, 208, 226), width=2)
    y = 150
    for text, scale in PHOTO_LINES[lang]:
        font = _photo_font(int(70 * scale))
        draw.text((110 + rnd.randint(-6, 6), y), text,
                  fill=(28, 44, 110), font=font)
        y += 110
    pixels = paper.load()
    for _ in range(width * height // 60):
        px, py = rnd.randrange(width), rnd.randrange(height)
        r, g, b = pixels[px, py]
        noise = rnd.randint(-18, 18)
        pixels[px, py] = tuple(max(0, min(255, c + noise))
                               for c in (r, g, b))
    paper = paper.filter(ImageFilter.GaussianBlur(0.4))
    desk = Image.new("RGB", (width + 160, height + 160), (92, 78, 64))
    rotated = paper.rotate(0.7, resample=Image.BICUBIC, expand=True,
                           fillcolor=(92, 78, 64))
    desk.paste(rotated, ((desk.width - rotated.width) // 2,
                         (desk.height - rotated.height) // 2))
    out = io.BytesIO()
    desk.save(out, "JPEG", quality=90)
    return out.getvalue()


# ------------------------------------------------------------------ mails

def mail(*, sender: str, subject: str, date: str, message_id: str,
         body: str, to: str = OWN, attachments=(), boundary: str,
         extra_headers: dict | None = None) -> bytes:
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = date
    msg["Message-ID"] = message_id
    for name, value in (extra_headers or {}).items():
        msg[name] = value
    msg.set_content(body.strip("\n") + "\n")
    for filename, maintype, subtype, payload in attachments:
        msg.add_attachment(payload, maintype=maintype, subtype=subtype,
                           filename=filename)
    if msg.is_multipart():
        msg.set_boundary(boundary)
    return msg.as_bytes(policy=SMTP)


XLSX = ("application",
        "vnd.openxmlformats-officedocument.spreadsheetml.sheet")

# file names of the storyline per edition (the story key is shared)
STORY_FILES = {
    "de": {
        "01": "01_wasserverband_sonnleiten.eml",
        "02": "02_kessler_excel.eml",
        "03": "03_brandl_pdf.eml",
        "04": "04_moser_foto.eml",
        "05": "05_brunner_rabattgruppe.eml",
        "06": "06_steiner_nachbestellung.eml",
        "07": "07_steiner_wie_letztes_mal.eml",
        "08": "08_hofer_artikelnummern.eml",
        "09": "09_gruber_weiterleitung_leitner.eml",
        "10": "10_nordic_englisch.eml",
        "11": "11_sonnberg_plausibilitaet.eml",
        "12": "12_wagner_rueckfrage.eml",
    },
    "en": {
        "01": "01_wasserverband_sonnleiten.eml",
        "02": "02_kessler_excel.eml",
        "03": "03_brandl_pdf.eml",
        "04": "04_moser_photo.eml",
        "05": "05_brunner_discount_group.eml",
        "06": "06_steiner_reorder.eml",
        "07": "07_steiner_same_as_last_time.eml",
        "08": "08_hofer_article_numbers.eml",
        "09": "09_gruber_forward_leitner.eml",
        "10": "10_nordic_german.eml",
        "11": "11_sonnberg_plausibility.eml",
        "12": "12_wagner_clarification.eml",
    },
}
REPLY_FILES = {
    "de": {"09": "09_leitner_bestellung.eml", "12": "12_wagner_antwort.eml"},
    "en": {"09": "09_leitner_order.eml", "12": "12_wagner_reply.eml"},
}
HISTORY_FILES = {
    "H1": "H1_steiner_lindenhof.eml",
    "H2": "H2_steiner_seeblick.eml",
    "H3": "H3_steiner_kindergarten.eml",
}


def _mid(lang: str, local: str, domain: str) -> str:
    prefix = "demo" if lang == "de" else f"demo-{lang}"
    return f"<{prefix}-{local}@{domain}>"


def _boundary(lang: str, key: str) -> str:
    return f"=_demo-{key}" if lang == "de" else f"=_demo-{lang}-{key}"


def inquiries(lang: str = "de") -> dict:
    files = STORY_FILES[lang]
    de = lang == "de"
    return {
        files["01"]: mail(
            sender="DI Karin Reiter <k.reiter@wv-sonnleiten.example.at>",
            subject=_pick(lang, "Anfrage Armaturen Hochbehälter Sonnleiten",
                          "Request for quotation – valves for the Sonnleiten "
                          "reservoir"),
            date="Tue, 22 Sep 2026 07:42:00 +0200",
            message_id=_mid(lang, _pick(lang, "01.hochbehaelter",
                                        "01.reservoir"),
                            "wv-sonnleiten.example.at"),
            boundary=_boundary(lang, "01"),
            body="""
Sehr geehrte Damen und Herren,

im Zuge der Sanierung des Hochbehälters Sonnleiten bitten wir um Ihr
Angebot für folgende Armaturen:

1. 6 Stk Absperrklappe DN150 PN16, GGG40, Zwischenflansch, Medium Trinkwasser
2. 4 Stk Absperrklappe DN200 PN16, GGG40, Zwischenflansch, Medium Trinkwasser
3. 10 Stk Kugelhahn DN25 PN40, Edelstahl 1.4408, Innengewinde

Liefertermin: 13.11.2026

Lieferadresse:
Wasserverband Sonnleiten – Baustelle Hochbehälter
Quellenweg 14
4661 Sonnleiten
Österreich

Mit freundlichen Grüßen
DI Karin Reiter
Wasserverband Sonnleiten · Amtsplatz 2 · 4660 Sonnleiten
""" if de else """
Dear Sir or Madam,

as part of the refurbishment of the Sonnleiten elevated reservoir we
kindly ask for your quotation for the following valves:

1. 6 pcs butterfly valve DN150 PN16, GGG40, wafer type, medium drinking water
2. 4 pcs butterfly valve DN200 PN16, GGG40, wafer type, medium drinking water
3. 10 pcs ball valve DN25 PN40, stainless steel 1.4408, female thread

Delivery date: 13 November 2026

Delivery address:
Wasserverband Sonnleiten – reservoir site
Quellenweg 14
4661 Sonnleiten
Austria

Kind regards
DI Karin Reiter
Wasserverband Sonnleiten · Amtsplatz 2 · 4660 Sonnleiten
"""),
        files["02"]: mail(
            sender="Jonas Kessler <j.kessler@kessler-gebaeudetechnik.example.de>",
            subject=_pick(lang, "Materialanfrage Logistikhalle West BA 2",
                          "Material request Logistics Hall West, phase 2"),
            date="Tue, 22 Sep 2026 09:05:00 +0200",
            message_id=_mid(lang, _pick(lang, "02.logistikhalle",
                                        "02.logistics-hall"),
                            "kessler-gebaeudetechnik.example.de"),
            boundary=_boundary(lang, "02"),
            body="""
Guten Morgen,

anbei unsere Materialliste für die Logistikhalle West (BA 2), bitte um
Ihr Angebot.

Viele Grüße
Jonas Kessler
Kessler Gebäudetechnik GmbH
""" if de else """
Good morning,

please find attached our material list for the Logistics Hall West
(phase 2) – we would appreciate your quotation.

Best regards
Jonas Kessler
Kessler Gebäudetechnik GmbH
""",
            attachments=[(_pick(lang,
                                "Materialanfrage_Logistikhalle_West_RevB.xlsx",
                                "Material_request_Logistics_Hall_West_RevB.xlsx"),
                          *XLSX, excel_kessler(lang))]),
        files["03"]: mail(
            sender="DI Lukas Brandl <l.brandl@ib-brandl.example.at>",
            subject=_pick(lang, "LV-Auszug Heizzentrale Schulzentrum Nord",
                          "BoQ excerpt – heating plant Schulzentrum Nord"),
            date="Tue, 22 Sep 2026 10:18:00 +0200",
            message_id=_mid(lang, _pick(lang, "03.schulzentrum",
                                        "03.school-campus"),
                            "ib-brandl.example.at"),
            boundary=_boundary(lang, "03"),
            body="""
Sehr geehrte Damen und Herren,

im Anhang finden Sie den LV-Auszug für die Armaturen der Heizzentrale
Schulzentrum Nord. Bitte beachten Sie die angegebenen
Betriebstemperaturen.

Mit freundlichen Grüßen
DI Lukas Brandl
Ingenieurbüro Brandl & Partner
""" if de else """
Dear Sir or Madam,

please find attached the bill-of-quantities excerpt for the valves of
the heating plant at the Schulzentrum Nord school campus. Please note
the stated operating temperatures.

Kind regards
DI Lukas Brandl
Ingenieurbüro Brandl & Partner
""",
            attachments=[(_pick(lang,
                                "LV-Auszug_Heizzentrale_Schulzentrum_Nord.pdf",
                                "BoQ_excerpt_Heating_plant_Schulzentrum_Nord.pdf"),
                          "application", "pdf", pdf_brandl(lang))]),
        files["04"]: mail(
            sender="Stefan Moser <s.moser@moser-installationen.example.at>",
            subject=_pick(lang, "Liste vom Monteur – BV Volksschule Au",
                          "List from our fitter – Au primary school"),
            date="Tue, 22 Sep 2026 11:02:00 +0200",
            message_id=_mid(lang, _pick(lang, "04.volksschule",
                                        "04.primary-school"),
                            "moser-installationen.example.at"),
            boundary=_boundary(lang, "04"),
            body="""
Hallo,

anbei ein Foto von der Liste unseres Monteurs. Bitte um ein Angebot.

Gruß
Stefan Moser
Installationen Moser GmbH
""" if de else """
Hello,

attached is a photo of our fitter's list. Please send us a quotation.

Regards
Stefan Moser
Installationen Moser GmbH
""",
            attachments=[("IMG_20260922_1047.jpg", "image", "jpeg",
                          photo_moser(lang))]),
        files["05"]: mail(
            sender="Eva Brunner <e.brunner@brunner-anlagenbau.example.at>",
            subject=_pick(lang,
                          "Anfrage Absperrklappen Brauerei Sudhaus-Erweiterung",
                          "Request for quotation – butterfly valves, "
                          "brewhouse extension"),
            date="Tue, 22 Sep 2026 13:26:00 +0200",
            message_id=_mid(lang, _pick(lang, "05.sudhaus", "05.brewhouse"),
                            "brunner-anlagenbau.example.at"),
            boundary=_boundary(lang, "05"),
            body="""
Sehr geehrte Damen und Herren,

für die Erweiterung des Sudhauses benötigen wir:

Pos. 1: 8 Stk Absperrklappe DN100 PN16, Edelstahl 1.4408, Zwischenflansch
Pos. 2: 5 Stk Absperrklappe DN80 PN16, GGG40, Zwischenflansch

Liefertermin: 20.11.2026

Mit freundlichen Grüßen
Eva Brunner
Brunner Anlagenbau GmbH
""" if de else """
Dear Sir or Madam,

for the extension of the brewhouse we require:

Item 1: 8 pcs butterfly valve DN100 PN16, stainless steel 1.4408, wafer type
Item 2: 5 pcs butterfly valve DN80 PN16, GGG40, wafer type

Delivery date: 20 November 2026

Kind regards
Eva Brunner
Brunner Anlagenbau GmbH
"""),
        files["06"]: mail(
            sender="Peter Steiner <p.steiner@steiner-haustechnik.example.at>",
            subject=_pick(lang, "Anfrage Absperrklappen Wohnbau Mühlfeld",
                          "Request for quotation – butterfly valves, "
                          "Mühlfeld housing project"),
            date="Wed, 23 Sep 2026 08:14:00 +0200",
            message_id=_mid(lang, "06.muehlfeld",
                            "steiner-haustechnik.example.at"),
            boundary=_boundary(lang, "06"),
            body="""
Hallo Herr Berger,

für das Wohnbauprojekt Mühlfeld brauchen wir:

- 9 Stk Absperrklappe DN100 PN16, GGG40, Zwischenflansch
- 4 Stk Absperrklappe DN125 PN16, GGG40, Zwischenflansch

Danke und Gruß
Peter Steiner
Haustechnik Steiner GmbH
""" if de else """
Hello Mr Berger,

for the Mühlfeld housing project we need:

- 9 pcs butterfly valve DN100 PN16, GGG40, wafer type
- 4 pcs butterfly valve DN125 PN16, GGG40, wafer type

Thanks and regards
Peter Steiner
Haustechnik Steiner GmbH
"""),
        files["07"]: mail(
            sender="Peter Steiner <p.steiner@steiner-haustechnik.example.at>",
            subject=_pick(lang, "Nachbestellung BV Wohnpark Au",
                          "Repeat order – Wohnpark Au"),
            date="Wed, 23 Sep 2026 08:31:00 +0200",
            message_id=_mid(lang, "07.wohnpark",
                            "steiner-haustechnik.example.at"),
            boundary=_boundary(lang, "07"),
            body="""
Hallo Herr Berger,

für den Wohnpark Au bitte nochmal dasselbe wie letztes Mal, gleiche
Stückzahlen. Lieferung wie gehabt auf die Baustelle.

Danke!
Peter Steiner
""" if de else """
Hello Mr Berger,

for the Wohnpark Au please send us the same as last time again, same
quantities. Delivery to the site as usual.

Thanks!
Peter Steiner
"""),
        files["08"]: mail(
            sender="Florian Hofer <f.hofer@hofer-metallbau.example.at>",
            subject=_pick(lang, "Anfrage nach Artikelnummern",
                          "Request for quotation by item number"),
            date="Wed, 23 Sep 2026 09:47:00 +0200",
            message_id=_mid(lang, _pick(lang, "08.artikel", "08.items"),
                            "hofer-metallbau.example.at"),
            boundary=_boundary(lang, "08"),
            body="""
Hallo,

bitte um Angebot für folgende Artikel aus Ihrem Katalog:

Pos. 1: 10 Stk Kugelhahn, Art.-Nr. KH-25-40-14408
Pos. 2: 6 Stk Absperrklappe DN80 PN10 GGG40, Art.-Nr. AK-80-16-GGG04

Danke, Gruß
Florian Hofer
Metallbau Hofer KG
""" if de else """
Hello,

please quote the following items from your catalogue:

Item 1: 10 pcs ball valve, item no. KH-25-40-14408
Item 2: 6 pcs butterfly valve DN80 PN10 GGG40, item no. AK-80-16-GGG04

Thanks, regards
Florian Hofer
Metallbau Hofer KG
"""),
        files["09"]: mail(
            sender="Martina Gruber <m.gruber@alpenarmatur.example.at>",
            subject=_pick(lang,
                          "WG: Anfrage Kugelhähne und Klappen Heizhaus Nord",
                          "FW: Request for quotation – ball valves and "
                          "butterfly valves, Heating Plant North"),
            date="Wed, 23 Sep 2026 11:15:00 +0200",
            message_id=_mid(lang, _pick(lang, "09.weiterleitung",
                                        "09.forward"),
                            "alpenarmatur.example.at"),
            boundary=_boundary(lang, "09"),
            body="""
Hallo Team,

bitte anbieten – die Kundin hat mich direkt angeschrieben.

LG Martina

-------- Weitergeleitete Nachricht --------
Von: Andrea Leitner <a.leitner@leitner-heizungsbau.example.at>
Datum: 23.09.2026, 10:58
An: Martina Gruber <m.gruber@alpenarmatur.example.at>
Betreff: Anfrage Kugelhähne und Klappen Heizhaus Nord

Sehr geehrte Frau Gruber,

für die Sanierung Heizhaus Nord bitten wir um Ihr Angebot:

- 8 Stk Kugelhahn DN20 PN40, 1.4408, Innengewinde
- 4 Stk Absperrklappe DN125 PN16, GGG40, Zwischenflansch

Mit freundlichen Grüßen
Andrea Leitner
Leitner Heizungsbau GmbH
""" if de else """
Hi team,

please quote – the customer wrote to me directly.

Best, Martina

-------- Forwarded message --------
From: Andrea Leitner <a.leitner@leitner-heizungsbau.example.at>
Date: 23/09/2026, 10:58
To: Martina Gruber <m.gruber@alpenarmatur.example.at>
Subject: Request for quotation – ball valves and butterfly valves, Heating Plant North

Dear Ms Gruber,

for the refurbishment of the Heating Plant North we kindly ask for your
quotation:

- 8 pcs ball valve DN20 PN40, 1.4408, female thread
- 4 pcs butterfly valve DN125 PN16, GGG40, wafer type

Kind regards
Andrea Leitner
Leitner Heizungsbau GmbH
"""),
        # the German set's foreign-language inquiry is English; the
        # English set's is German — the detection scene keeps its contrast
        files["10"]: mail(
            sender="Lars Mikkelsen <lars.mikkelsen@nordic-process.example.com>",
            subject=_pick(lang,
                          "Request for quotation - butterfly valves North "
                          "Harbour project",
                          "Anfrage Absperrklappen Projekt Nordhafen"),
            date="Wed, 23 Sep 2026 14:40:00 +0200",
            message_id=_mid(lang, _pick(lang, "10.rfq", "10.anfrage"),
                            "nordic-process.example.com"),
            boundary=_boundary(lang, "10"),
            body="""
Dear Sir or Madam,

please send us your best offer for the following items for our North
Harbour project:

1) 12 pcs butterfly valve DN150 PN16, body ductile iron GGG40, wafer
2) 6 pcs butterfly valve DN200 PN10, disc stainless steel 1.4408, wafer

We are looking forward to your quotation.

Kind regards
Lars Mikkelsen
Purchasing, Nordic Process Solutions A/S
""" if de else """
Sehr geehrte Damen und Herren,

bitte senden Sie uns Ihr bestes Angebot für folgende Positionen für
unser Projekt Nordhafen:

1) 12 Stk Absperrklappe DN150 PN16, Gehäuse Sphäroguss GGG40, Zwischenflansch
2) 6 Stk Absperrklappe DN200 PN10, Scheibe Edelstahl 1.4408, Zwischenflansch

Wir freuen uns auf Ihr Angebot.

Mit freundlichen Grüßen
Lars Mikkelsen
Einkauf, Nordic Process Solutions A/S
"""),
        files["11"]: mail(
            sender="Stefan Huemer <s.huemer@sonnberg-waerme.example.at>",
            subject=_pick(lang, "Anfrage Armaturen Übergabestation",
                          "Request for quotation – valves for a heat "
                          "transfer station"),
            date="Thu, 24 Sep 2026 08:05:00 +0200",
            message_id=_mid(lang, _pick(lang, "11.uebergabestation",
                                        "11.transfer-station"),
                            "sonnberg-waerme.example.at"),
            boundary=_boundary(lang, "11"),
            body="""
Guten Tag,

für eine Übergabestation benötigen wir:

1. 3 Stk Kugelhahn DN150 PN40, Edelstahl, Innengewinde
2. 6 Stk Kugelhahn DN25 PN40, Edelstahl, Innengewinde

Mit freundlichen Grüßen
Stefan Huemer
Nahwärme Sonnberg GmbH
""" if de else """
Good afternoon,

for a heat transfer station we require:

1. 3 pcs ball valve DN150 PN40, stainless steel, female thread
2. 6 pcs ball valve DN25 PN40, stainless steel, female thread

Kind regards
Stefan Huemer
Nahwärme Sonnberg GmbH
"""),
        files["12"]: mail(
            sender="Thomas Wagner <t.wagner@wagner-gebaeudetechnik.example.at>",
            subject=_pick(lang, "Anfrage Absperrklappen Hallenbad Sonnwald",
                          "Request for quotation – butterfly valves, "
                          "Sonnwald indoor pool"),
            date="Thu, 24 Sep 2026 09:20:00 +0200",
            message_id=_mid(lang, _pick(lang, "12.hallenbad",
                                        "12.indoor-pool"),
                            "wagner-gebaeudetechnik.example.at"),
            boundary=_boundary(lang, "12"),
            body="""
Hallo zusammen,

für die Sanierung des Hallenbads Sonnwald benötigen wir kurzfristig:

- 8 Stück Absperrklappen DN100
- 4 Stück Absperrklappen DN150

Bitte um Ihr Angebot.

Beste Grüße
Thomas Wagner
Gebäudetechnik Wagner GmbH
""" if de else """
Hello all,

for the refurbishment of the Sonnwald indoor swimming pool we need at
short notice:

- 8 pieces butterfly valves DN100
- 4 pieces butterfly valves DN150

Please send us your quotation.

Best regards
Thomas Wagner
Gebäudetechnik Wagner GmbH
"""),
    }


def history(lang: str = "de") -> dict:
    """Haustechnik Steiner's earlier inquiries: they become the SENT
    quotes (Stammrabatt 8 % at the time) behind the discount-history
    alert and the 'wie letztes Mal' reference."""
    def steiner(key, subject, date, lines):
        if lang == "de":
            body = ("Hallo Herr Berger,\n\nbitte um Ihr Angebot:\n\n"
                    + "\n".join(f"- {line}" for line in lines)
                    + "\n\nDanke und Gruß\nPeter Steiner\n"
                      "Haustechnik Steiner GmbH\n")
        else:
            body = ("Hello Mr Berger,\n\nplease send us your quotation for:\n\n"
                    + "\n".join(f"- {line}" for line in lines)
                    + "\n\nThanks and regards\nPeter Steiner\n"
                      "Haustechnik Steiner GmbH\n")
        return mail(
            sender="Peter Steiner <p.steiner@steiner-haustechnik.example.at>",
            subject=subject, date=date,
            message_id=_mid(lang, key, "steiner-haustechnik.example.at"),
            boundary=_boundary(lang, key),
            body=body)

    def line(qty, dn, pn):
        return _pick(lang,
                     f"{qty} Stk Absperrklappe DN{dn} PN{pn}, GGG40, "
                     f"Zwischenflansch",
                     f"{qty} pcs butterfly valve DN{dn} PN{pn}, GGG40, "
                     f"wafer type")
    return {
        HISTORY_FILES["H1"]: steiner(
            "h1.lindenhof",
            _pick(lang, "Anfrage Absperrklappen Wohnanlage Lindenhof",
                  "Request for quotation – butterfly valves, Lindenhof "
                  "housing estate"),
            "Mon, 06 Jul 2026 08:10:00 +0200",
            [line(6, 100, 16), line(4, 80, 16)]),
        HISTORY_FILES["H2"]: steiner(
            "h2.seeblick",
            _pick(lang, "Anfrage Klappen Bürohaus Seeblick",
                  "Request for quotation – butterfly valves, Seeblick "
                  "office building"),
            "Tue, 04 Aug 2026 09:30:00 +0200",
            [line(8, 100, 16), line(4, 150, 16)]),
        HISTORY_FILES["H3"]: steiner(
            "h3.kindergarten",
            _pick(lang, "Anfrage Absperrklappen Kindergarten Au",
                  "Request for quotation – butterfly valves, Au "
                  "kindergarten"),
            "Thu, 03 Sep 2026 07:55:00 +0200",
            [line(5, 100, 16), line(2, 65, 16)]),
    }


def replies(lang: str = "de") -> dict:
    """Customer answers the demo run threads onto OUR outbound mail at
    run time (In-Reply-To/References are added then — our Message-IDs
    only exist after the send)."""
    files = REPLY_FILES[lang]
    de = lang == "de"
    return {
        files["09"]: mail(
            sender="Andrea Leitner <a.leitner@leitner-heizungsbau.example.at>",
            subject=_pick(lang, "AW: Ihr Angebot Heizhaus Nord",
                          "RE: Your quotation Heating Plant North"),
            date="Thu, 24 Sep 2026 15:12:00 +0200",
            message_id=_mid(lang, _pick(lang, "09.bestellung", "09.order"),
                            "leitner-heizungsbau.example.at"),
            boundary=_boundary(lang, "r09"),
            body="""
Sehr geehrte Damen und Herren,

anbei unsere Bestellung B-2026-118 zu Ihrem Angebot für das Heizhaus
Nord. Wir bestellen wie angeboten.

Mit freundlichen Grüßen
Andrea Leitner
Leitner Heizungsbau GmbH
""" if de else """
Dear Sir or Madam,

please find attached our purchase order B-2026-118 against your
quotation for the Heating Plant North. We order as quoted.

Kind regards
Andrea Leitner
Leitner Heizungsbau GmbH
""",
            attachments=[(_pick(lang, "Bestellung_B-2026-118.pdf",
                                "Purchase_order_B-2026-118.pdf"),
                          "application", "pdf",
                          pdf_bestellung_leitner(lang))]),
        files["12"]: mail(
            sender="Thomas Wagner <t.wagner@wagner-gebaeudetechnik.example.at>",
            subject=_pick(lang, "AW: Anfrage Absperrklappen Hallenbad Sonnwald",
                          "RE: Request for quotation – butterfly valves, "
                          "Sonnwald indoor pool"),
            date="Fri, 25 Sep 2026 08:03:00 +0200",
            message_id=_mid(lang, _pick(lang, "12.antwort", "12.reply"),
                            "wagner-gebaeudetechnik.example.at"),
            boundary=_boundary(lang, "r12"),
            body="""
Hallo,

danke für die schnelle Rückfrage: beide Positionen in PN16, Gehäuse und
Scheibe in Edelstahl 1.4408 (Beckenwasser mit Chlor).

Beste Grüße
Thomas Wagner
""" if de else """
Hello,

thanks for the quick query: both items in PN16, body and disc in
stainless steel 1.4408 (pool water with chlorine).

Best regards
Thomas Wagner
"""),
    }


def edition(lang: str) -> dict:
    """{relative path: bytes} of one edition — what `main` writes and
    what the byte-stability test compares against the committed files."""
    out = {}
    for folder, files in (("inquiries", inquiries(lang)),
                          ("history", history(lang)),
                          ("replies", replies(lang))):
        for name, payload in files.items():
            out[f"{folder}/{name}"] = payload
    return out


def main(argv=None) -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--lang", choices=(*LANGUAGES, "all"), default="all")
    args = ap.parse_args(argv)
    langs = LANGUAGES if args.lang == "all" else (args.lang,)
    for lang in langs:
        root = root_for(lang)
        for relative, payload in edition(lang).items():
            target = root / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
            print(f"{target.relative_to(DEMO).as_posix()}: "
                  f"{len(payload)} Bytes")


if __name__ == "__main__":
    main()
