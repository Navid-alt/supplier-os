"""File-to-text parsers: every attachment becomes trustworthy canonical
text, the uniform input for extraction. Pure functions — no DB, no queue;
the pipeline wiring (worker, transitions, storage in the raw store) lands
with the extraction chain so the pipeline goes live whole.

Parser philosophy: preserve, don't interpret. Garbage rows, merged-cell
holes and footnotes stay in the text exactly where they are — deciding what
matters is extraction's job, and the golden cases test extraction against
precisely this untidiness.

Scope (v1 2026-07-20, widened 2026-09-25 for M1 capture completeness):
xlsx via openpyxl, legacy .xls via xlrd (cached formula values, the file
format stores them), CSV/TSV/.txt with encoding + delimiter sniffing,
.docx (paragraphs AND tables, footnotes) via zipfile + the safexml DTD
gate, forwarded mails (.eml / message/rfc822 — Outlook's "als Anlage
weiterleiten") with their own attachments, PDF text layer via pdfplumber
with a whole-document OCR fallback for scans, images via Tesseract
(German). The extension decides before the MIME label (Windows labels
.csv as application/vnd.ms-excel) and magic bytes correct lying
extensions (.xls that is really xlsx, or an ERP's tab/HTML export).

.doc, .msg, .zip, .rtf and the OpenDocument formats stay UNSUPPORTED:
recognized, recorded with a parse_error, and surfaced to extraction as
'Anhang NICHT lesbar' — a customer's list inside a .doc must never
vanish silently. Unknown junk (.p7s, .vcf, winmail.dat) is unsupported
WITHOUT an error and stays quiet. OCR runs with Tesseract defaults; image
preprocessing only happens once the scan/photo golden-case scores prove
it's the bottleneck (measure first, then invest).
"""

import codecs
import csv
import html as html_lib
import io
import re
import zipfile
from dataclasses import dataclass

CELL_SEP = "\t|\t"
# below this many characters per page on average, a PDF is treated as a
# scan and the whole document goes through OCR
MIN_CHARS_PER_PAGE = 30
OCR_LANG = "deu"
OCR_RENDER_SCALE = 3.0  # 72dpi * 3 = 216dpi, plenty for Tesseract

XLSX_TYPES = {".xlsx",
              "application/vnd.openxmlformats-officedocument"
              ".spreadsheetml.sheet"}
XLS_TYPES = {".xls", "application/vnd.ms-excel"}
CSV_TYPES = {".csv", ".tsv", "text/csv", "application/csv",
             "text/comma-separated-values", "text/tab-separated-values"}
TEXT_TYPES = {".txt", "text/plain"}
DOCX_TYPES = {".docx",
              "application/vnd.openxmlformats-officedocument"
              ".wordprocessingml.document"}
EML_TYPES = {".eml", "message/rfc822"}
PDF_TYPES = {".pdf", "application/pdf"}
IMAGE_TYPES = {".jpg", ".jpeg", ".png", ".tif", ".tiff",
               "image/jpeg", "image/png", "image/tiff"}
# recognized content formats we deliberately do not parse: they carry
# customer content, so they are flagged loudly (parse_error), never
# dropped quietly like unknown junk
UNSUPPORTED_TYPES = {".doc", ".msg", ".zip", ".rar", ".7z", ".rtf",
                     ".odt", ".ods", ".pages", ".numbers",
                     "application/msword", "application/vnd.ms-outlook",
                     "application/zip", "application/x-zip-compressed",
                     "application/rtf", "text/rtf",
                     "application/vnd.oasis.opendocument.text",
                     "application/vnd.oasis.opendocument.spreadsheet"}

_KINDS = (("xlsx", XLSX_TYPES), ("xls", XLS_TYPES), ("csv", CSV_TYPES),
          ("text", TEXT_TYPES), ("docx", DOCX_TYPES), ("eml", EML_TYPES),
          ("pdf", PDF_TYPES), ("image", IMAGE_TYPES),
          ("unsupported", UNSUPPORTED_TYPES))

ZIP_MAGIC = b"PK\x03\x04"
OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
# docx is a zip: bound what we look at before the XML parser sees it
DOCX_MAX_ENTRIES = 2000
DOCX_MAX_XML_BYTES = 20 * 1024 * 1024     # one UNCOMPRESSED part
MAX_EML_DEPTH = 2        # a forwarded mail inside a forwarded mail, no more


@dataclass(frozen=True)
class ParseResult:
    status: str            # parsed | unsupported | failed
    text: str = ""
    # openpyxl | xlrd | csv | text | html | docx | eml | pdfplumber | ocr
    parser: str | None = None
    error: str | None = None


# ------------------------------------------------------------------ xlsx

def parse_xlsx(payload: bytes) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(io.BytesIO(payload), read_only=True, data_only=True)
    # Second pass WITHOUT data_only: a formula cell whose file carries no
    # cached result reads as None under data_only=True — real Excel
    # always caches on save, but tool-generated sheets (ERP exports)
    # often do not, and a quantity column full of formulas silently
    # became empty text. The formula string is the honest fallback.
    raw = load_workbook(io.BytesIO(payload), read_only=True,
                        data_only=False)
    out = []
    for sheet, raw_sheet in zip(wb.worksheets, raw.worksheets, strict=True):
        if len(wb.worksheets) > 1:
            out.append(f"## Blatt: {sheet.title}")
        raw_rows = raw_sheet.iter_rows(values_only=True)
        for row in sheet.iter_rows(values_only=True):
            raw_row = next(raw_rows, ())
            cells = []
            for i, value in enumerate(row):
                if value is None and i < len(raw_row) \
                        and isinstance(raw_row[i], str) \
                        and raw_row[i].startswith("="):
                    cells.append(raw_row[i])      # uncached formula
                else:
                    cells.append("" if value is None else str(value))
            while cells and cells[-1] == "":
                cells.pop()
            out.append(CELL_SEP.join(cells))
    wb.close()
    raw.close()
    return "\n".join(out).strip("\n")


# ------------------------------------------------------------------- xls

def _xls_cell(book, cell) -> str:
    import xlrd

    if cell.ctype in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
        return ""
    if cell.ctype == xlrd.XL_CELL_NUMBER:
        # BIFF stores every number as a float: "20.0" for a quantity of 20
        # would read differently from the xlsx path, which yields int 20
        value = cell.value
        return str(int(value)) if value.is_integer() else str(value)
    if cell.ctype == xlrd.XL_CELL_DATE:
        try:
            return str(xlrd.xldate_as_datetime(cell.value, book.datemode))
        except (ValueError, OverflowError, xlrd.xldate.XLDateError):
            return str(cell.value)       # out-of-range serial: keep the raw
    if cell.ctype == xlrd.XL_CELL_BOOLEAN:
        return str(bool(cell.value))
    if cell.ctype == xlrd.XL_CELL_ERROR:
        return xlrd.error_text_from_code.get(cell.value, "#FEHLER")
    return str(cell.value)


def parse_xls(payload: bytes) -> str:
    """Legacy BIFF .xls. Formula cells read as their CACHED result — the
    .xls format always stores one, so the openpyxl uncached-formula
    fallback has no equivalent here. Same row/sheet text shape as xlsx."""
    import xlrd

    book = xlrd.open_workbook(file_contents=payload, on_demand=True)
    out = []
    try:
        for index in range(book.nsheets):
            sheet = book.sheet_by_index(index)
            if book.nsheets > 1:
                out.append(f"## Blatt: {sheet.name}")
            for r in range(sheet.nrows):
                cells = [_xls_cell(book, cell) for cell in sheet.row(r)]
                while cells and cells[-1] == "":
                    cells.pop()
                out.append(CELL_SEP.join(cells))
            book.unload_sheet(index)
    finally:
        book.release_resources()
    return "\n".join(out).strip("\n")


# -------------------------------------------------------------- csv/text

def decode_text(payload: bytes) -> str:
    """BOM first (utf-8-sig, utf-16 — Excel's 'Unicode-Text' export),
    then strict utf-8, then cp1252 (German Windows exports). A decoded
    text with NUL bytes is binary that was mislabeled — refused, so the
    attachment is flagged instead of becoming garbage for extraction."""
    if payload.startswith(codecs.BOM_UTF8):
        text = payload[len(codecs.BOM_UTF8):].decode("utf-8", "replace")
    elif payload.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        text = payload.decode("utf-16", "replace")
    else:
        try:
            text = payload.decode("utf-8")
        except UnicodeDecodeError:
            text = payload.decode("cp1252", "replace")
    if "\x00" in text:
        raise ValueError("binary content (NUL bytes) — not a text file")
    return text


def _sniff_delimiter(lines: list[str]) -> str | None:
    """The delimiter whose split gives the most CONSISTENT column count
    over the sample, then the most columns, then ; before tab before ,.
    csv.Sniffer picks ',' on German files whose decimal commas outnumber
    the semicolons; consistency across rows does not fall for that."""
    sample = [line for line in lines[:50] if line.strip()]
    if not sample:
        return None
    best, best_key = None, None
    for order, delimiter in enumerate((";", "\t", ",")):
        if not any(delimiter in line for line in sample):
            continue
        counts = [len(row) for row in csv.reader(sample, delimiter=delimiter)]
        modal = max(set(counts), key=lambda n: (counts.count(n), n))
        if modal < 2:
            continue
        key = (counts.count(modal) / len(counts), modal, -order)
        if best_key is None or key > best_key:
            best, best_key = delimiter, key
    return best


def parse_csv(payload: bytes) -> str:
    text = decode_text(payload)
    lines = text.splitlines()
    delimiter = _sniff_delimiter(lines)
    if delimiter is None:
        return text.strip("\n")          # one column: the lines ARE the rows
    out = []
    for row in csv.reader(lines, delimiter=delimiter):
        while row and row[-1].strip() == "":
            row.pop()
        out.append(CELL_SEP.join(cell.strip() for cell in row))
    return "\n".join(out).strip("\n")


_ROW_END_RE = re.compile(r"</tr\s*>", re.I)
_CELL_END_RE = re.compile(r"</t[dh]\s*>", re.I)
_TAG_RE = re.compile(r"<[^>]+>")


def parse_html_table(text: str) -> str:
    """ERP 'Excel' exports that are really an HTML table saved as .xls:
    rows -> lines, cells -> CELL_SEP. Linear, no backtracking regexes —
    the intake stripper's lesson (app.intake._strip_blocks)."""
    from app.intake import _strip_blocks

    out = []
    for row in _ROW_END_RE.split(_strip_blocks(text)):
        cells = [" ".join(html_lib.unescape(_TAG_RE.sub(" ", cell)).split())
                 for cell in _CELL_END_RE.split(row)]
        while cells and cells[-1] == "":
            cells.pop()
        if cells:
            out.append(CELL_SEP.join(cells))
    return "\n".join(out).strip("\n")


# ------------------------------------------------------------------ docx

_W_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
# content-control / custom-XML wrappers carry ordinary paragraphs/rows
_WRAPPERS = {_W_NS + "sdt", _W_NS + "sdtContent", _W_NS + "customXml",
             _W_NS + "smartTag"}


def _w_children(element, tag: str):
    """Direct children named `tag`, looking through wrapper elements."""
    for child in element:
        if child.tag == _W_NS + tag:
            yield child
        elif child.tag in _WRAPPERS:
            yield from _w_children(child, tag)


def _paragraph_text(paragraph) -> str:
    parts = []
    for node in paragraph.iter():
        if node.tag == _W_NS + "t" and node.text:
            parts.append(node.text)     # w:delText (tracked deletions) and
        elif node.tag == _W_NS + "tab":  # w:instrText (field codes) are
            parts.append("\t")          # other tags: never read as text
        elif node.tag in (_W_NS + "br", _W_NS + "cr"):
            parts.append("\n")
        elif node.tag == _W_NS + "noBreakHyphen":
            parts.append("-")
    return "".join(parts)


def _docx_blocks(container, out: list[str]) -> None:
    for child in container:
        if child.tag == _W_NS + "p":
            out.append(_paragraph_text(child))
        elif child.tag == _W_NS + "tbl":
            for row in _w_children(child, "tr"):
                cells = []
                for cell in _w_children(row, "tc"):
                    # nested tables flatten into their cell's text
                    texts = (_paragraph_text(p)
                             for p in cell.iter(_W_NS + "p"))
                    cells.append(" ".join(t.strip() for t in texts
                                          if t.strip()))
                while cells and cells[-1] == "":
                    cells.pop()
                out.append(CELL_SEP.join(cells))
        elif child.tag in _WRAPPERS:
            _docx_blocks(child, out)


def _read_zip_member(archive: zipfile.ZipFile, name: str) -> bytes | None:
    try:
        info = archive.getinfo(name)
    except KeyError:
        return None
    with archive.open(info) as handle:
        data = handle.read(DOCX_MAX_XML_BYTES + 1)
    if len(data) > DOCX_MAX_XML_BYTES:
        # the declared size is attacker-controlled; the bounded read is not
        raise ValueError(f"{name} exceeds {DOCX_MAX_XML_BYTES} bytes "
                         "uncompressed — refused")
    return data


def parse_docx(payload: bytes) -> str:
    """Body paragraphs and tables in document order, then footnotes and
    endnotes (the xlsx lesson: a footnote can carry the Werkstoff).
    Every XML part goes through the safexml DTD gate."""
    from app.tenders import safexml

    with zipfile.ZipFile(io.BytesIO(payload)) as archive:
        if len(archive.infolist()) > DOCX_MAX_ENTRIES:
            raise ValueError(f"docx holds more than {DOCX_MAX_ENTRIES} "
                             "entries — refused")
        document = _read_zip_member(archive, "word/document.xml")
        if document is None:
            raise ValueError("no word/document.xml — not a Word document")
        notes = [(label, _read_zip_member(archive, name))
                 for label, name in (("Fußnoten", "word/footnotes.xml"),
                                     ("Endnoten", "word/endnotes.xml"))]

    out: list[str] = []
    body = safexml.fromstring(document).find(_W_NS + "body")
    if body is not None:
        _docx_blocks(body, out)
    for label, data in notes:
        if not data:
            continue
        texts = []
        for note in safexml.fromstring(data):
            # ids -1/0 are Word's separator pseudo-notes, not content
            if note.get(_W_NS + "id") in ("-1", "0"):
                continue
            _docx_blocks(note, texts)
        texts = [t for t in texts if t.strip()]
        if texts:
            out.append(f"## {label}")
            out.extend(texts)
    return "\n".join(out).strip("\n")


# ------------------------------------------------------------------- eml

def parse_eml_attachment(payload: bytes, depth: int = 0) -> str:
    """A forwarded-as-attachment mail: its own headers (the ORIGINAL
    sender lives here), body, and attachments parsed recursively up to
    MAX_EML_DEPTH. Nested failures are stated inline, never dropped."""
    import email
    import email.policy

    from app.intake import _content, _html_to_text, attachment_bytes

    message = email.message_from_bytes(payload, policy=email.policy.default)
    out = []
    for label, header in (("Von", "From"), ("An", "To"),
                          ("Datum", "Date"), ("Betreff", "Subject")):
        try:
            value = message.get(header)
        except Exception:                 # malformed header: skip, not fail
            value = None
        if value:
            out.append(f"{label}: {value}")
    part = message.get_body(preferencelist=("plain",))
    if part is not None:
        out.append(_content(part))
    else:
        part = message.get_body(preferencelist=("html",))
        if part is not None:
            out.append(_html_to_text(_content(part)))
    for attachment in message.iter_attachments():
        name = attachment.get_filename() or "attachment"
        inner = attachment_bytes(attachment)
        if depth + 1 > MAX_EML_DEPTH:
            out.append(f"--- Anhang NICHT lesbar: {name} "
                       f"(Verschachtelung zu tief) ---")
            continue
        result = _parse(name, attachment.get_content_type(), inner,
                        depth + 1)
        if result.status == "parsed":
            out.append(f"--- Anhang: {name} ---")
            out.append(result.text)
        elif result.error or result.status == "failed":
            out.append(f"--- Anhang NICHT lesbar: {name} "
                       f"({result.status}) ---")
    return "\n\n".join(out).strip("\n")


# ------------------------------------------------------------------- pdf

def _pdf_text_layer(payload: bytes) -> tuple[list[str], int]:
    import pdfplumber

    with pdfplumber.open(io.BytesIO(payload)) as pdf:
        pages = [page.extract_text() or "" for page in pdf.pages]
    return pages, len(pages)


def _pdf_ocr(payload: bytes) -> str:
    import pypdfium2
    import pytesseract

    doc = pypdfium2.PdfDocument(payload)
    try:
        texts = []
        for page in doc:
            image = page.render(scale=OCR_RENDER_SCALE).to_pil()
            texts.append(pytesseract.image_to_string(image, lang=OCR_LANG))
        return "\n\n".join(texts)
    finally:
        doc.close()


def parse_pdf(payload: bytes) -> tuple[str, str]:
    """Returns (text, parser_used). Thin/absent text layer -> scan -> OCR
    for the whole document (mixed documents are all-or-nothing in v1)."""
    # Decided PER PAGE, not on the document average: a one-page native
    # cover letter in front of nine scanned LV pages satisfied the
    # average gate, took the pdfplumber path, and silently dropped every
    # scanned page. Any thin page now sends the WHOLE document to OCR --
    # native pages render fine for Tesseract, so the cost is CPU, never
    # lost content.
    pages, n_pages = _pdf_text_layer(payload)
    if pages and all(len(page.strip()) >= MIN_CHARS_PER_PAGE
                     for page in pages):
        return "\n\n".join(pages), "pdfplumber"
    return _pdf_ocr(payload), "ocr"


# ----------------------------------------------------------------- image

def parse_image(payload: bytes) -> str:
    import pytesseract
    from PIL import Image, ImageSequence

    image = Image.open(io.BytesIO(payload))
    # multi-frame TIFF (the classic fax shape): PIL opens frame 0 only --
    # pages 2..n of a faxed inquiry were silently never OCR'd
    texts = [pytesseract.image_to_string(frame.convert("RGB"),
                                         lang=OCR_LANG)
             for frame in ImageSequence.Iterator(image)]
    return "\n\n".join(texts)


# ---------------------------------------------------------------- router

def _kind(name: str, mime: str) -> str | None:
    """Extension FIRST, then the MIME label: Windows sends .csv as
    application/vnd.ms-excel, and checking the label first routed a CSV
    into the BIFF reader."""
    ext = ("." + name.rsplit(".", 1)[-1].lower()) if "." in name else ""
    mime = (mime or "").split(";")[0].strip().lower()
    for probe in (ext, mime):
        if not probe:
            continue
        for kind, types in _KINDS:
            if probe in types:
                return kind
    return None


def _zip_flavor(payload: bytes) -> str | None:
    try:
        with zipfile.ZipFile(io.BytesIO(payload)) as archive:
            names = set(archive.namelist()[:DOCX_MAX_ENTRIES])
    except (zipfile.BadZipFile, ValueError, OSError):
        return None
    if "word/document.xml" in names:
        return "docx"
    if "xl/workbook.xml" in names:
        return "xlsx"
    return None


def _sniff(kind: str, payload: bytes) -> str:
    """Magic bytes over the label for the office family: a renamed xlsx
    sent as .xls, a .doc saved as .docx, and the ERP 'Excel export' that
    is really tab-separated text or an HTML table all occur in the wild."""
    if kind not in ("xls", "xlsx", "docx", "csv"):
        return kind
    if payload.startswith(ZIP_MAGIC):
        return _zip_flavor(payload) or kind
    if payload.startswith(OLE2_MAGIC):
        # OLE2 is BIFF (.xls) or a legacy Word/Outlook file
        return "xls" if kind in ("xls", "xlsx", "csv") else "unsupported"
    if kind == "xls":
        head = payload[:2048].lstrip().lower()
        return "html" if head.startswith((b"<", b"\xef\xbb\xbf<")) \
            else "csv"
    return kind


def _parse(name: str, mime: str, payload: bytes, depth: int) -> ParseResult:
    kind = _kind(name or "", mime or "")
    if kind is None:
        return ParseResult("unsupported")      # unknown junk: quiet
    kind = _sniff(kind, payload)
    if kind == "unsupported":
        ext = name.rsplit(".", 1)[-1].lower() if "." in (name or "") \
            else (mime or "?")
        return ParseResult("unsupported",
                           error=f"Format nicht unterstützt ({ext})")
    try:
        if kind == "xlsx":
            return ParseResult("parsed", parse_xlsx(payload), "openpyxl")
        if kind == "xls":
            return ParseResult("parsed", parse_xls(payload), "xlrd")
        if kind == "csv":
            return ParseResult("parsed", parse_csv(payload), "csv")
        if kind == "html":
            return ParseResult("parsed",
                               parse_html_table(decode_text(payload)), "html")
        if kind == "text":
            return ParseResult("parsed", decode_text(payload).strip("\n"),
                               "text")
        if kind == "docx":
            return ParseResult("parsed", parse_docx(payload), "docx")
        if kind == "eml":
            return ParseResult("parsed",
                               parse_eml_attachment(payload, depth), "eml")
        if kind == "pdf":
            text, parser = parse_pdf(payload)
            return ParseResult("parsed", text, parser)
        text = parse_image(payload)
        return ParseResult("parsed", text, "ocr")
    except Exception as e:  # per-attachment containment, never a crash
        return ParseResult("failed", error=f"{type(e).__name__}: {e}")


def parse_attachment(name: str, mime: str, payload: bytes) -> ParseResult:
    """One attachment in, one honest outcome out. Failures are per-
    attachment: the caller records them and carries on with the rest."""
    return _parse(name, mime, payload, 0)
