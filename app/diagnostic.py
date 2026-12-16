"""The Diagnose (baseline measurement workflow): a redacted sample set
runs through the pipeline, a human labels what the system read,
the score becomes the report chapter 'Gemessene Ausgangslage' — and 30
days after the report the raw data is gone.

  ingest_folder   loose files (.eml .pdf .xlsx .xls .csv .docx images
                  .txt) -> the CAPTURE ingestion path (one capture per
                  file, idempotent per batch + file content), each
                  inquiry tagged with the batch; per-file containment.
                  Diagnose inquiries never mail anyone (app.mailer
                  sink_only): their clarifications land in the sink.
  export_workbook one row per position x field: what the system read,
                  its confidence, 'korrekt? (j/n)', 'richtiger Wert'.
  score           the labeled workbook -> per-field accuracy (exact
                  match after normalization, no partial credit — the
                  ratified eval rules), calibration buckets (reported
                  separately, never blended), gap detection (over-asking
                  counts as an error), time-to-draft; JSON + German PDF.
                  --final stamps report_date and purge_after (+30 days).
  purge_batch     the Art.-17 purge for every inquiry of the batch; a
                  one-shot job armed by --final runs it at purge_after
                  (schedule_purge), the weekly redaction job is the
                  backstop for batches past it (purge_due_batches).
"""

import hashlib
import io
import logging
import mimetypes
import statistics
import uuid
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from xml.sax.saxutils import escape

from sqlalchemy import func, select

from app.models import (
    Clarification,
    Correction,
    DiagnosticBatch,
    Inquiry,
    InquiryEvent,
    Position,
)
from app.time_utils import VIENNA

PURGE_DAYS = 30
FILE_SUFFIXES = {".eml", ".pdf", ".xlsx", ".xls", ".csv", ".docx", ".txt",
                 ".jpg", ".jpeg", ".png", ".tif", ".tiff"}
_MIME = {".eml": "message/rfc822", ".pdf": "application/pdf",
         ".xlsx": "application/vnd.openxmlformats-officedocument."
                  "spreadsheetml.sheet",
         ".xls": "application/vnd.ms-excel", ".csv": "text/csv",
         ".docx": "application/vnd.openxmlformats-officedocument."
                  "wordprocessingml.document",
         ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".png": "image/png",
         ".tif": "image/tiff", ".tiff": "image/tiff"}
DEFAULT_ACTOR = "operator:diagnose"
SUBJECT_PREFIX = "Diagnose"
# the fields a position is labeled on, in reading order
LABEL_FIELDS = ("product_family", "quantity", "dn", "pn", "werkstoff",
                "anschluss", "medium", "liefertermin", "temperatur")
FIELD_DE = {"product_family": "Produktart", "quantity": "Menge",
            "dn": "DN", "pn": "PN", "werkstoff": "Werkstoff",
            "anschluss": "Anschluss", "medium": "Medium",
            "liefertermin": "Liefertermin", "temperatur": "Temperatur"}
FIELDS_SHEET = "Felder"
INQUIRIES_SHEET = "Anfragen"
FIELD_HEADERS = ("Anfrage", "Betreff / Datei", "Position", "Feld",
                 "Extrahierter Wert", "Konfidenz", "korrekt? (j/n)",
                 "richtiger Wert", "manuell geändert", "position_id",
                 "feld_key")
INQUIRY_HEADERS = ("Anfrage", "Betreff / Datei", "Status", "Positionen",
                   "fehlende Positionen (Anzahl)",
                   "erfundene Positionen (Anzahl)", "Bemerkung",
                   "inquiry_id")
YES = {"j", "ja", "y", "yes", "x", "1", "true", "wahr"}
NO = {"n", "nein", "no", "0", "false", "falsch"}


class DiagnosticError(Exception):
    pass


# ------------------------------------------------------------ batches

def get_batch(session, name: str) -> DiagnosticBatch:
    batch = session.execute(select(DiagnosticBatch).where(
        DiagnosticBatch.name == name)).scalars().first()
    if batch is None:
        raise DiagnosticError(f"Diagnose {name!r} unbekannt")
    return batch


def batch_inquiries(session, batch: DiagnosticBatch) -> list[Inquiry]:
    return session.execute(
        select(Inquiry).where(Inquiry.diagnostic_batch_id == batch.id)
        .order_by(Inquiry.created_at, Inquiry.id)).scalars().all()


# ------------------------------------------------------------ ingest

@dataclass
class IngestLine:
    file: str
    status: str               # created | bereits | uebersprungen | fehler
    inquiry_id: str | None = None
    note: str | None = None


@dataclass
class IngestSummary:
    batch: str
    lines: list[IngestLine] = field(default_factory=list)

    def count(self, status: str) -> int:
        return sum(line.status == status for line in self.lines)


def _capture_id(batch_name: str, payload: bytes) -> str:
    """Idempotent per batch AND file content: re-running the ingest on
    the same folder hits the capture's Message-ID dedupe, while another
    batch with the same sample gets its own inquiry."""
    return hashlib.sha256(batch_name.encode("utf-8") + b"\0"
                          + payload).hexdigest()[:32]


def _discard_raw(session, message_id: str | None) -> None:
    """A capture refused AFTER its raw files were archived: delete them,
    so no prospect data outlives the rollback outside every purge path."""
    from app import rawstore
    from app.models import InboundMessage
    if not message_id:
        return
    row = session.execute(select(InboundMessage).where(
        InboundMessage.message_id_header == message_id)).scalars().first()
    if row is None:
        return
    uris = [row.raw_uri] + [a.get("uri") for a in row.attachments or []]
    for uri in uris:
        path = rawstore.resolve(uri) if uri else None
        if path is not None and path.exists():
            with suppress(OSError):
                path.unlink()


def ingest_folder(session_factory, folder: Path, batch_name: str,
                  actor: str = DEFAULT_ACTOR, dispatch=None
                  ) -> IngestSummary:
    """Every loose file in folder (sorted, not recursive) -> one capture,
    one transaction each. dispatch(result) hands a committed inquiry to
    the pipeline (the capture route's hand-off); None = app default."""
    from app.capture import CaptureError, CaptureFile, submit_capture
    if dispatch is None:
        from app.workers.intake import dispatch
    folder = Path(folder)
    if not folder.is_dir():
        raise DiagnosticError(f"{folder} ist kein Ordner")
    batch_name = batch_name.strip()
    if not batch_name or len(batch_name) > 128:
        raise DiagnosticError("Diagnose-Name fehlt oder ist zu lang")

    session = session_factory()
    try:
        batch = session.execute(select(DiagnosticBatch).where(
            DiagnosticBatch.name == batch_name)).scalars().first()
        if batch is None:
            batch = DiagnosticBatch(name=batch_name)
            session.add(batch)
            session.commit()
        elif batch.purged_at is not None or batch.report_date is not None:
            raise DiagnosticError(
                f"Diagnose {batch_name!r} ist abgeschlossen "
                f"(Bericht/Löschung) — neue Proben brauchen einen neuen "
                f"Namen")
        batch_id = batch.id
    finally:
        session.close()

    summary = IngestSummary(batch_name)
    for path in sorted(folder.iterdir()):
        if not path.is_file() or path.name.startswith("."):
            continue
        suffix = path.suffix.lower()
        if suffix not in FILE_SUFFIXES:
            summary.lines.append(IngestLine(
                path.name, "uebersprungen",
                note=f"Dateityp {suffix or '(ohne)'} nicht unterstützt"))
            continue
        session = session_factory()
        try:
            payload = path.read_bytes()
            note, files = None, []
            if suffix == ".txt":
                try:
                    note = payload.decode("utf-8-sig")
                except UnicodeDecodeError:
                    note = payload.decode("cp1252", errors="replace")
            else:
                files = [CaptureFile(path.name, _MIME.get(suffix) or (
                    mimetypes.guess_type(path.name)[0] or ""), payload)]
            result = submit_capture(
                session, reviewer=actor, note=note, files=files,
                subject=f"{SUBJECT_PREFIX} {batch_name}: {path.name}",
                capture_id=_capture_id(batch_name, payload))
            if result.status == "duplicate":
                inquiry = session.get(Inquiry, result.inquiry_id)
                owner = (inquiry.diagnostic_batch_id if inquiry is not None
                         else None)
                session.rollback()
                if owner == batch_id:
                    line = IngestLine(path.name, "bereits",
                                      str(result.inquiry_id),
                                      "bereits erfasst")
                    try:
                        dispatch(result)      # re-arms a stuck inquiry
                    except Exception as exc:
                        line.note += (f" (Warteschlange nicht erreichbar: "
                                      f"{type(exc).__name__})")
                    summary.lines.append(line)
                else:
                    summary.lines.append(IngestLine(
                        path.name, "uebersprungen",
                        str(result.inquiry_id),
                        "gleiche Datei gehört zu einer anderen Anfrage"))
                continue
            if result.status != "created":
                _discard_raw(session, result.message_id)
                session.rollback()
                summary.lines.append(IngestLine(
                    path.name, "uebersprungen",
                    note=f"nicht als neue Anfrage erfasst "
                         f"({result.status})"))
                continue
            inquiry = session.get(Inquiry, result.inquiry_id)
            inquiry.diagnostic_batch_id = batch_id
            session.commit()
            line = IngestLine(path.name, "created", str(result.inquiry_id))
            try:
                dispatch(result)
            except Exception as exc:
                line.note = (f"gespeichert, Verarbeitung nicht eingeplant "
                             f"({type(exc).__name__}) — erneut ingest "
                             f"ausführen")
            summary.lines.append(line)
        except Exception as exc:          # per-file containment
            session.rollback()
            message = (exc.message if isinstance(exc, CaptureError)
                       else str(exc))
            summary.lines.append(IngestLine(
                path.name, "fehler",
                note=f"{type(exc).__name__}: {message}"[:300]))
        finally:
            session.close()
    return summary


# ------------------------------------------------------------ export

def _subject(session, inquiry: Inquiry) -> str:
    from app.models import InboundMessage
    subject = session.execute(
        select(InboundMessage.subject)
        .where(InboundMessage.inquiry_id == inquiry.id)
        .order_by(InboundMessage.received_at)).scalars().first()
    return subject or ""


def _extracted(position: Position, field_name: str):
    """The stored value a row shows and grades (canonical form)."""
    if field_name == "quantity":
        if position.quantity is None:
            return None
        return [position.quantity, position.unit or "Stk"]
    if field_name == "product_family":
        return position.product_family
    return (position.specs or {}).get(field_name)


def _display(field_name: str, value) -> str | None:
    from app.quoting import fmt_qty
    from app.review import display_value
    if value is None:
        return None
    if field_name == "quantity":
        return f"{fmt_qty(value[0])} {value[1]}".replace(".", ",")
    return display_value(field_name, value)


def _changed_fields(session, inquiry_ids) -> set:
    """(position_id, field) a reviewer edited — excluded from grading:
    the stored value is then the human's, not the system's."""
    rows = session.execute(
        select(Correction.record_id, Correction.field)
        .where(Correction.inquiry_id.in_(inquiry_ids),
               Correction.entity == "position")).all()
    return {(str(record_id), field_name) for record_id, field_name in rows}


def export_workbook(session, batch: DiagnosticBatch) -> bytes:
    import openpyxl
    from openpyxl.styles import Font, PatternFill

    from app.export import _text as cell_text

    if batch.purged_at is not None:
        raise DiagnosticError(f"Diagnose {batch.name!r} ist gelöscht")
    inquiries = batch_inquiries(session, batch)
    changed = _changed_fields(session, [i.id for i in inquiries] or
                              [uuid.uuid4()])
    book = openpyxl.Workbook()
    guide = book.active
    guide.title = "Anleitung"
    for line in (
            f"Diagnose {batch.name} — Bewertung der gelesenen Werte",
            "",
            "Blatt 'Felder': eine Zeile je Position und Feld.",
            "korrekt? (j/n): j = der extrahierte Wert stimmt (auch: Feld "
            "leer und in der Anfrage wirklich nicht angegeben).",
            "n = falsch oder fehlend: dann 'richtiger Wert' so eintragen, "
            "wie er in der Anfrage steht (z. B. DN 50, PN16, V4A, KW 34, "
            "5 Stk). 'richtiger Wert' leer bei n = das Feld steht NICHT in "
            "der Anfrage (der Wert wurde erfunden).",
            "Leere Zeilen zählen als nicht bewertet.",
            "Blatt 'Anfragen': Positionen, die das System ganz übersehen "
            "oder erfunden hat, als Anzahl eintragen.",
            "Spalten position_id / feld_key / inquiry_id nicht ändern.",
            "",
            "Bewertet wird exakt nach Normalisierung, ohne Teilpunkte "
            "(dieselben Regeln wie die Qualitätsmessung des Systems)."):
        guide.append([cell_text(line)])

    sheet = book.create_sheet(FIELDS_SHEET)
    sheet.append(list(FIELD_HEADERS))
    inq_sheet = book.create_sheet(INQUIRIES_SHEET)
    inq_sheet.append(list(INQUIRY_HEADERS))
    for inquiry in inquiries:
        subject = _subject(session, inquiry)
        positions = session.execute(
            select(Position).where(Position.inquiry_id == inquiry.id)
            .order_by(Position.line_no)).scalars().all()
        inq_sheet.append([str(inquiry.id)[:8], cell_text(subject),
                          inquiry.status, len(positions), None, None, None,
                          str(inquiry.id)])
        for position in positions:
            extra = [k for k in sorted(position.specs or {})
                     if k not in LABEL_FIELDS]
            for field_name in LABEL_FIELDS + tuple(extra):
                value = _extracted(position, field_name)
                confidence = (position.confidence or {}).get(field_name)
                sheet.append([
                    str(inquiry.id)[:8], cell_text(subject),
                    position.line_no, FIELD_DE.get(field_name, field_name),
                    cell_text(_display(field_name, value) or ""),
                    float(confidence) if confidence is not None else None,
                    None, None,
                    ("ja" if (str(position.id), field_name) in changed
                     else None),
                    str(position.id), field_name])
    for ws in (sheet, inq_sheet):
        for cell in ws[1]:
            cell.font = Font(bold=True)
    fill = PatternFill("solid", fgColor="FFF2CC")
    for column in ("G", "H"):
        for cell in sheet[column][1:]:
            cell.fill = fill
    for column in ("E", "F"):
        for cell in inq_sheet[column][1:]:
            cell.fill = fill
    sheet.column_dimensions["E"].width = 28
    sheet.column_dimensions["H"].width = 28
    for column in ("J", "K"):
        sheet.column_dimensions[column].hidden = True
    inq_sheet.column_dimensions["H"].hidden = True
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


# ------------------------------------------------------------ scoring

def _sheet_rows(book, title: str, headers: tuple) -> list[dict]:
    if title not in book.sheetnames:
        raise DiagnosticError(f"Blatt {title!r} fehlt in der Arbeitsmappe")
    rows = list(book[title].iter_rows(values_only=True))
    if not rows:
        return []
    header = [str(h).strip() if h is not None else "" for h in rows[0]]
    missing = [h for h in headers if h not in header]
    if missing:
        raise DiagnosticError(f"Blatt {title!r}: Spalten fehlen: {missing}")
    index = {h: header.index(h) for h in headers}
    return [{h: (row[i] if i < len(row) else None) for h, i in index.items()}
            for row in rows[1:] if any(v is not None for v in row)]


def _verdict(value) -> bool | None:
    if value is None:
        return None
    if isinstance(value, bool):
        return value
    text = str(value).strip().lower()
    if not text:
        return None
    if text in YES:
        return True
    if text in NO:
        return False
    raise DiagnosticError(f"'korrekt?' = {value!r}: nur j oder n")


def _label_text(value) -> str | None:
    if value is None:
        return None
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    return text or None


def _family_key(text) -> str | None:
    from app.normalization import fold_text, scan_family
    if text is None:
        return None
    folded = fold_text(str(text)).strip()
    return scan_family(str(text)) or folded.replace(" ", "") or None


def _key(field_name: str, value, ref: date):
    """Both sides through the SAME normalization (evals.grader)."""
    from evals.grader import _pred_key
    if value is None:
        return None
    if field_name == "product_family":
        return _family_key(value)
    return _pred_key(field_name, value, ref)


def _truth_value(field_name: str, text: str, ref: date):
    """A labeler's text as a canonical value for the gap engine (only
    presence and enum membership matter there)."""
    from app.normalization import OK, normalize, normalize_quantity
    if field_name == "product_family":
        return _family_key(text)
    if field_name == "quantity":
        norm = normalize_quantity(text)
        return list(norm.value) if norm.status == OK else text
    norm = normalize(field_name, text, ref=ref)
    return norm.value if norm.status == OK else text


def _minutes(delta: timedelta) -> float:
    return round(delta.total_seconds() / 60, 1)


def _percentile(values: list, q: float):
    if not values:
        return None
    ordered = sorted(values)
    index = min(len(ordered) - 1, max(0, round(q * (len(ordered) - 1))))
    return ordered[index]


def _load_score_sheets(labeled: Path) -> tuple[list[dict], list[dict]]:
    import openpyxl

    book = openpyxl.load_workbook(labeled, read_only=True, data_only=True)
    try:
        field_rows = _sheet_rows(book, FIELDS_SHEET, (
            "position_id", "feld_key", "korrekt? (j/n)", "richtiger Wert"))
        inquiry_rows = _sheet_rows(book, INQUIRIES_SHEET, (
            "inquiry_id", "fehlende Positionen (Anzahl)",
            "erfundene Positionen (Anzahl)"))
    finally:
        book.close()
    return field_rows, inquiry_rows


def _score_field_rows(
    field_rows: list[dict],
    positions: dict[str, Position],
    by_id: dict[str, Inquiry],
    changed: set[tuple[str, str]],
) -> tuple[dict[str, dict], list[dict], dict[str, dict], int, int, list[str]]:
    fields: dict[str, dict] = {}
    records: list[dict] = []
    unlabeled = changed_rows = 0
    label_errors: list[str] = []
    truth_specs: dict[str, dict] = {}       # position_id -> field -> value

    def tally(name: str) -> dict:
        return fields.setdefault(name, {"correct": 0, "total": 0,
                                        "hallucinated": 0})

    for row in field_rows:
        position = positions.get(str(row["position_id"] or ""))
        field_name = str(row["feld_key"] or "").strip()
        if position is None or not field_name:
            label_errors.append(f"Zeile mit unbekannter Position "
                                f"{row['position_id']!r}")
            continue
        inquiry = by_id[str(position.inquiry_id)]
        ref = inquiry.created_at.astimezone(VIENNA).date()
        extracted = _extracted(position, field_name)
        truth = truth_specs.setdefault(str(position.id), {})
        verdict = _verdict(row["korrekt? (j/n)"])
        text = _label_text(row["richtiger Wert"])
        if (str(position.id), field_name) in changed:
            changed_rows += 1
            truth[field_name] = extracted
            continue
        if verdict is None:
            unlabeled += 1
            truth[field_name] = extracted
            continue
        confidence = (position.confidence or {}).get(field_name)
        if verdict:
            truth[field_name] = extracted
            if extracted is None:
                continue                 # correctly absent: not scored
            tally(field_name)["total"] += 1
            tally(field_name)["correct"] += 1
            records.append({"field": field_name, "correct": True,
                            "confidence": confidence})
            continue
        if text is None:
            truth[field_name] = None
            if extracted is None:
                label_errors.append(
                    f"Position {position.line_no} ({str(inquiry.id)[:8]}), "
                    f"{field_name}: 'n' ohne Wert, aber auch nichts "
                    f"extrahiert")
                continue
            tally(field_name)["hallucinated"] += 1
            records.append({"field": field_name, "correct": False,
                            "hallucinated": True,
                            "confidence": confidence})
            continue
        truth[field_name] = _truth_value(field_name, text, ref)
        correct = (extracted is not None
                   and _key(field_name, extracted, ref)
                   == _key(field_name, text, ref))
        tally(field_name)["total"] += 1
        tally(field_name)["correct"] += correct
        if extracted is not None:
            records.append({"field": field_name, "correct": correct,
                            "confidence": confidence})

    for stats in fields.values():
        stats["accuracy"] = (round(stats["correct"] / stats["total"], 4)
                             if stats["total"] else None)
    return fields, records, truth_specs, unlabeled, changed_rows, label_errors


def _count_position_errors(
    inquiry_rows: list[dict],
) -> tuple[int, int, list[str]]:
    missing_positions = invented_positions = 0
    errors: list[str] = []
    for row in inquiry_rows:
        for key, target in (("fehlende Positionen (Anzahl)", "missing"),
                            ("erfundene Positionen (Anzahl)", "invented")):
            value = row.get(key)
            if value in (None, ""):
                continue
            try:
                count = int(Decimal(str(value).strip()))
            except Exception:
                errors.append(f"Anfrage {row.get('inquiry_id')}: "
                              f"{key} = {value!r} ist keine Zahl")
                continue
            if target == "missing":
                missing_positions += count
            else:
                invented_positions += count
    return missing_positions, invented_positions, errors


def _evaluate_gap_detection(
    session, inquiries: list[Inquiry], positions: dict[str, Position],
    truth_specs: dict[str, dict],
) -> dict:
    """Gap detection over extracted vs labeled truth; over-asking counts as
    an error."""
    from app.gap_check import check_positions, load_matrix
    from app.review import identified_lines

    matrix = load_matrix(session)
    asked = under = over = expected = 0
    for inquiry in inquiries:
        inquiry_positions = [p for p in positions.values()
                             if p.inquiry_id == inquiry.id]
        if not inquiry_positions:
            continue
        events = session.execute(
            select(InquiryEvent).where(InquiryEvent.inquiry_id == inquiry.id)
            .order_by(InquiryEvent.created_at)).scalars().all()
        identified = identified_lines(events)

        def as_dicts(truthful: bool, _positions=inquiry_positions,
                     _identified=identified):
            out = []
            for p in _positions:
                values = truth_specs.get(str(p.id), {}) if truthful else {}
                specs = {k: values.get(k, v)
                         for k, v in (p.specs or {}).items()}
                specs.update({
                    name: value for name, value in values.items()
                    if name not in ("quantity", "product_family")
                })
                specs = {k: v for k, v in specs.items() if v is not None}
                out.append({"line_no": p.line_no,
                            "product_family": values.get(
                                "product_family", p.product_family),
                            "specs": specs,
                            "quantity": values.get("quantity", p.quantity),
                            "identified_by": _identified.get(p.line_no)})
            return out

        system = {(g["line_no"], g["field"]) for g in
                  check_positions(as_dicts(False), matrix).missing}
        truth = {(g["line_no"], g["field"]) for g in
                 check_positions(as_dicts(True), matrix).missing}
        asked += len(system & truth)
        over += len(system - truth)
        under += len(truth - system)
        expected += len(truth)

    return {
        "asked_correct": asked, "over_asked": over,
        "under_asked": under, "expected": expected,
        "recall": round(asked / expected, 4) if expected else None,
    }


def _compute_time_to_draft(session, inquiries: list[Inquiry]) -> dict:
    """Arrival -> the first thing a human could act on (a quote draft in
    review, a clarification draft, or a phone park)."""
    drafted, pending = [], 0
    for inquiry in inquiries:
        event_at = session.execute(
            select(func.min(InquiryEvent.created_at))
            .where(InquiryEvent.inquiry_id == inquiry.id,
                   InquiryEvent.to_state.in_(
                       ("in_review", "awaiting_clarification")))).scalar()
        clarification_at = session.execute(
            select(func.min(Clarification.created_at))
            .where(Clarification.inquiry_id == inquiry.id)).scalar()
        moments = [m for m in (event_at, clarification_at) if m is not None]
        if moments:
            drafted.append(_minutes(min(moments) - inquiry.created_at))
        else:
            pending += 1

    return {
        "drafted": len(drafted), "pending": pending,
        "median_minutes": (round(statistics.median(drafted), 1)
                           if drafted else None),
        "p90_minutes": _percentile(drafted, 0.9),
        "max_minutes": max(drafted) if drafted else None,
    }


def score(session, batch: DiagnosticBatch, labeled: Path,
          now: datetime | None = None) -> dict:
    """The labeled workbook -> the measured baseline. Pure reading; the
    caller decides whether this is --final."""
    from evals.calibration import bucket_table, global_threshold

    if batch.purged_at is not None:
        raise DiagnosticError(f"Diagnose {batch.name!r} ist gelöscht — "
                              f"nichts mehr zu bewerten")
    now = now or datetime.now(timezone.utc)
    field_rows, inquiry_rows = _load_score_sheets(labeled)

    inquiries = batch_inquiries(session, batch)
    by_id = {str(i.id): i for i in inquiries}
    inquiry_ids = [i.id for i in inquiries] or [uuid.uuid4()]
    positions = {str(p.id): p for p in session.execute(
        select(Position).where(Position.inquiry_id.in_(inquiry_ids))).scalars()}
    changed = _changed_fields(session, inquiry_ids)

    (fields, records, truth_specs, unlabeled,
     changed_rows, label_errors) = _score_field_rows(
        field_rows, positions, by_id, changed)
    correct = sum(s["correct"] for s in fields.values())
    total = sum(s["total"] for s in fields.values())
    missing_positions, invented_positions, pos_errors = _count_position_errors(
        inquiry_rows)
    label_errors.extend(pos_errors)
    gaps = _evaluate_gap_detection(session, inquiries, positions, truth_specs)
    time_to_draft = _compute_time_to_draft(session, inquiries)

    with_confidence = [r for r in records if r["confidence"] is not None]
    buckets = bucket_table(with_confidence)
    return {
        "batch": batch.name,
        "scored_at": now.isoformat(timespec="seconds"),
        "inquiries": len(inquiries),
        "positions": len(positions),
        "fields": dict(sorted(fields.items())),
        "overall": {"correct": correct, "total": total,
                    "accuracy": round(correct / total, 4) if total
                    else None,
                    "hallucinated": sum(s["hallucinated"]
                                        for s in fields.values())},
        "unlabeled_rows": unlabeled,
        "changed_rows": changed_rows,
        "label_errors": label_errors,
        "positions_missing": missing_positions,
        "positions_invented": invented_positions,
        "calibration": {"records": len(with_confidence),
                        "buckets": buckets,
                        "recommended_global_threshold":
                            (global_threshold(with_confidence)
                             if with_confidence else None)},
        "gaps": gaps,
        "time_to_draft": time_to_draft,
        "final": False,
        "report_date": None,
        "purge_after": None,
        "purge_latest": None,
    }


def finalize(session, batch: DiagnosticBatch, report: dict,
             now: datetime | None = None) -> dict:
    """--final: the report date and the purge date (+30 days). Once."""
    if batch.report_date is not None:
        raise DiagnosticError(
            f"Diagnose {batch.name!r} ist bereits abgeschlossen (Bericht "
            f"vom {batch.report_date.astimezone(VIENNA):%d.%m.%Y})")
    now = now or datetime.now(timezone.utc)
    batch.report_date = now
    batch.purge_after = now + timedelta(days=PURGE_DAYS)
    session.flush()
    return {**report, "final": True,
            "report_date": now.isoformat(timespec="seconds"),
            "purge_after": batch.purge_after.isoformat(timespec="seconds"),
            "purge_latest": latest_purge(batch.purge_after).isoformat(
                timespec="seconds")}


# a weekly run needs seconds to minutes; this bounds its re-arm drift
_RUN_MARGIN = timedelta(hours=1)


def latest_purge(purge_after: datetime) -> datetime:
    """The latest moment the samples are gone even if the one-shot purge
    job never ran (queue down at scheduling time): the next weekly
    redaction run (app.workers.followup.REDACTION_INTERVAL). The report
    promises this bound, never a bare date only the one-shot job keeps
    (review find: 'am <Datum> gelöscht' was up to a week early)."""
    from app.workers.followup import REDACTION_INTERVAL
    return purge_after + REDACTION_INTERVAL + _RUN_MARGIN


def schedule_purge(batch: DiagnosticBatch) -> bool:
    """Arm the one-shot purge (app.workers.followup.diagnostic_purge_job)
    just after purge_after — RQ schedules in whole seconds, so a job at
    the exact instant could run a fraction early and find nothing due.
    False = the queue was unreachable: the weekly run is the backstop,
    within latest_purge()."""
    try:
        from app.workers.followup import diagnostic_purge_job
        from app.workers.queue import enqueue_at
        enqueue_at("followup", batch.purge_after + timedelta(minutes=1),
                   diagnostic_purge_job, str(batch.id))
        return True
    except Exception as exc:
        logging.getLogger(__name__).warning(
            "diagnostic: Löschung von %r nicht eingeplant (%s: %s)",
            batch.name, type(exc).__name__, exc,
        )
        return False


# ------------------------------------------------------------ PDF

def _pct(value) -> str:
    if value is None:
        return "—"
    return f"{value * 100:.1f} %".replace(".", ",")


def _bucket_de(bucket: str) -> str:
    """'[0.9, 1.0]' (evals.calibration) -> '0,9 – 1,0'."""
    parts = [p.strip() for p in bucket.strip("[]()").split(",")]
    return " – ".join(p.replace(".", ",") for p in parts)


def _de(value, suffix="") -> str:
    if value is None:
        return "—"
    return f"{value:.1f}".replace(".", ",") + suffix


def report_pdf(report: dict) -> bytes:
    from reportlab.lib import colors
    from reportlab.lib.pagesizes import A4
    from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
    from reportlab.lib.units import mm
    from reportlab.platypus import (
        Paragraph,
        SimpleDocTemplate,
        Spacer,
        Table,
        TableStyle,
    )

    styles = getSampleStyleSheet()
    body = ParagraphStyle("body", parent=styles["Normal"], fontSize=9.5,
                          leading=13)
    small = ParagraphStyle("small", parent=body, fontSize=8, leading=10,
                           textColor=colors.HexColor("#444444"))
    head = ParagraphStyle("head", parent=styles["Heading2"], fontSize=12,
                          spaceBefore=8, spaceAfter=3)
    title = ParagraphStyle("title", parent=styles["Title"], fontSize=17,
                           leading=21, spaceAfter=4)

    def table(rows, widths):
        t = Table(rows, colWidths=widths, hAlign="LEFT")
        t.setStyle(TableStyle([
            ("FONTNAME", (0, 0), (-1, 0), "Helvetica-Bold"),
            ("FONTSIZE", (0, 0), (-1, -1), 8.5),
            ("LINEBELOW", (0, 0), (-1, 0), 0.6, colors.black),
            ("ROWBACKGROUNDS", (0, 1), (-1, -1),
             [colors.white, colors.HexColor("#F3F4F6")]),
            ("ALIGN", (1, 0), (-1, -1), "RIGHT")]))
        return t

    scored = datetime.fromisoformat(report["scored_at"]).astimezone(VIENNA)
    overall = report["overall"]
    story = [
        Paragraph("Gemessene Ausgangslage", title),
        Paragraph(escape(
            f"Diagnose „{report['batch']}“ · Stand {scored:%d.%m.%Y}"
            + ("" if report["final"] else " · ENTWURF")), small),
        Spacer(1, 4 * mm),
        Paragraph(escape(
            f"Grundlage sind {report['inquiries']} Beispielanfragen aus "
            f"Ihrem Haus mit {report['positions']} erkannten Positionen. "
            f"Jede gelesene Angabe wurde von Hand gegen die Anfrage "
            f"geprüft; bewertet wurden {overall['total']} Angaben, davon "
            f"{overall['correct']} exakt richtig "
            f"({_pct(overall['accuracy'])})."), body),
        Paragraph("Genauigkeit je Feld", head)]
    rows = [["Feld", "richtig", "bewertet", "Genauigkeit", "erfunden"]]
    for name, stats in report["fields"].items():
        rows.append([FIELD_DE.get(name, name), stats["correct"],
                     stats["total"], _pct(stats["accuracy"]),
                     stats["hallucinated"]])
    rows.append(["Gesamt", overall["correct"], overall["total"],
                 _pct(overall["accuracy"]), overall["hallucinated"]])
    story.append(table(rows, [45 * mm, 22 * mm, 22 * mm, 28 * mm,
                              22 * mm]))
    story.append(Spacer(1, 2 * mm))
    story.append(Paragraph(escape(
        f"Positionen: {report['positions_missing']} ganz übersehen, "
        f"{report['positions_invented']} erfunden."), body))

    gaps = report["gaps"]
    story += [Paragraph("Rückfragen (fehlende Pflichtangaben)", head),
              Paragraph(escape(
                  f"Tatsächlich fehlende Angaben: {gaps['expected']}. "
                  f"Davon korrekt erkannt: {gaps['asked_correct']} "
                  f"({_pct(gaps['recall'])}); übersehen: "
                  f"{gaps['under_asked']}; zu viel gefragt (Angabe stand in "
                  f"der Anfrage): {gaps['over_asked']}."), body)]

    calibration = report["calibration"]
    story.append(Paragraph("Selbsteinschätzung (Kalibrierung)", head))
    if calibration["records"]:
        rows = [["angegebene Sicherheit", "Angaben", "tatsächlich richtig"]]
        rows += [[_bucket_de(b["bucket"]), b["n"], _pct(b["accuracy"])]
                 for b in calibration["buckets"] if b["n"]]
        story.append(table(rows, [45 * mm, 25 * mm, 35 * mm]))
        threshold = calibration["recommended_global_threshold"]
        story.append(Paragraph(escape(
            "Getrennt von der Genauigkeit ausgewiesen: wie verlässlich die "
            "eigene Sicherheitsangabe des Systems ist. "
            + (f"Empfohlene Prüfschwelle auf diesen Daten: "
               f"{threshold:.2f}".replace(".", ",") if threshold is not None
               else "Keine Schwelle erreicht das Ziel von 95 % — alles "
                    "unter Vorbehalt markieren.")), small))
    else:
        story.append(Paragraph("Keine Angaben mit Sicherheitswert.", body))

    timing = report["time_to_draft"]
    story += [Paragraph("Zeit bis zum prüffertigen Entwurf", head),
              Paragraph(escape(
                  f"Median {_de(timing['median_minutes'], ' min')}, "
                  f"90 % unter {_de(timing['p90_minutes'], ' min')}, "
                  f"längste {_de(timing['max_minutes'], ' min')} "
                  f"({timing['drafted']} Anfragen"
                  + (f"; {timing['pending']} ohne Entwurf"
                     if timing["pending"] else "") + ")."), body)]

    notes = [
        "Bewertung exakt nach Normalisierung, ohne Teilpunkte (DN 50 = "
        "DN50; ein falscher Werkstoff ist falsch, auch wenn ähnlich).",
        "Erfundene Angaben (im Original nicht vorhanden) zählen getrennt "
        "und nie als richtig.",
        f"Nicht bewertet: {report['unlabeled_rows']} unmarkierte Zeilen, "
        f"{report['changed_rows']} von Hand geänderte Werte.",
    ]
    if report["final"] and report["purge_after"]:
        purge = datetime.fromisoformat(report["purge_after"])
        latest = (datetime.fromisoformat(report["purge_latest"])
                  if report.get("purge_latest") else latest_purge(purge))
        notes.append(f"Datenschutz: Ihre Beispieldaten werden 30 Tage nach "
                     f"diesem Bericht gelöscht (geplant am "
                     f"{purge.astimezone(VIENNA):%d.%m.%Y}, spätestens am "
                     f"{latest.astimezone(VIENNA):%d.%m.%Y}).")
    else:
        notes.append("Datenschutz: Ihre Beispieldaten werden 30 Tage nach "
                     "dem Abschlussbericht gelöscht.")
    story.append(Paragraph("Methodik", head))
    story += [Paragraph(escape(f"• {n}"), small) for n in notes]

    buffer = io.BytesIO()
    SimpleDocTemplate(buffer, pagesize=A4, topMargin=16 * mm,
                      bottomMargin=16 * mm, leftMargin=18 * mm,
                      rightMargin=18 * mm,
                      title="Gemessene Ausgangslage").build(story)
    return buffer.getvalue()


# ------------------------------------------------------------ purge

def purge_batch(session, batch: DiagnosticBatch,
                now: datetime | None = None) -> dict:
    """The Art.-17 purge for every inquiry of the batch. Each inquiry in
    its own savepoint; purged_at is stamped only when ALL succeeded —
    a failure stays visible and the next run retries. Caller commits."""
    from app.redaction import purge_inquiry
    now = now or datetime.now(timezone.utc)
    stats = {"inquiries": 0, "failed": 0, "errors": []}
    for inquiry in batch_inquiries(session, batch):
        try:
            with session.begin_nested():
                purge_inquiry(session, inquiry.id, now=now)
            stats["inquiries"] += 1
        except Exception as exc:
            stats["failed"] += 1
            stats["errors"].append(f"{inquiry.id}: {exc}"[:300])
    if not stats["failed"]:
        batch.purged_at = now
    session.flush()
    return stats


def purge_due_batches(session, now: datetime | None = None) -> dict:
    """The weekly redaction job's part: every batch past purge_after."""
    now = now or datetime.now(timezone.utc)
    due = session.execute(select(DiagnosticBatch).where(
        DiagnosticBatch.purge_after.is_not(None),
        DiagnosticBatch.purge_after <= now,
        DiagnosticBatch.purged_at.is_(None))).scalars().all()
    out = {"batches": 0, "failed": 0}
    for batch in due:
        stats = purge_batch(session, batch, now)
        if stats["failed"]:
            out["failed"] += 1
            logging.getLogger(__name__).warning(
                "diagnostic: %s: %s Anfrage(n) nicht gelöscht — nächster Lauf "
                "versucht erneut: %s",
                batch.name, stats["failed"], stats["errors"],
            )
        else:
            out["batches"] += 1
    return out
