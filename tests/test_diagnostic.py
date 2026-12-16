"""The Diagnose: a prospect's samples through the capture path (tagged,
idempotent per batch, per-file containment), their mail never leaving
the box, the labeling workbook, the score (exact after normalization,
hallucinations apart, over-asking an error, calibration separate,
time-to-draft), --final's purge date, and the purge — by CLI and by the
weekly redaction job. DB-backed; auto-skips without a database."""

import io
import json
import uuid
from datetime import datetime, timedelta, timezone
from email.message import EmailMessage
from pathlib import Path

import openpyxl
import pytest
from sqlalchemy import select, text

import app.mailer as mailer_mod
from app import diagnostic, mailsink
from app.config import settings
from app.models import (
    Correction,
    DiagnosticBatch,
    InboundMessage,
    Inquiry,
    InquiryEvent,
    Position,
)
from app.state_machine import S, create_inquiry, transition

try:
    from app.db import SessionLocal, engine
    with engine.connect() as _c:
        _c.execute(text("select 1"))
    DB = True
except Exception:
    DB = False

pytestmark = pytest.mark.skipif(not DB, reason="no database reachable")


class NoSMTP:
    def __init__(self, *a, **k):
        raise AssertionError("a Diagnose sample must never reach SMTP")


@pytest.fixture()
def raw(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "raw_store_path", str(tmp_path / "raw"))
    monkeypatch.setattr(settings, "mail_sink_dir", "")
    monkeypatch.setattr(settings, "shadow_mode", False)
    return tmp_path / "raw"


@pytest.fixture()
def session(raw):
    s = SessionLocal()
    yield s
    s.rollback()
    s.close()


def batch_name() -> str:
    return f"test-{uuid.uuid4().hex[:10]}"


def sample_folder(tmp_path: Path) -> Path:
    folder = tmp_path / "proben"
    folder.mkdir()
    mail = EmailMessage()
    mail["From"] = "kunde@example.com"
    mail["To"] = "anfragen@firma.example"
    mail["Subject"] = "Anfrage Kugelhähne"
    mail["Message-ID"] = f"<{uuid.uuid4()}@example.com>"
    mail.set_content("Bitte um Angebot: 4 Kugelhähne DN25 PN40")
    (folder / "anfrage.eml").write_bytes(mail.as_bytes())
    (folder / "notiz.txt").write_text("2 Absperrklappen DN65 PN16 GGG40",
                                      encoding="utf-8")
    (folder / "tabelle.csv").write_text("Pos;Menge;Text\n1;3;Kugelhahn "
                                        "DN15\n", encoding="utf-8")
    (folder / "foto.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"\0" * 64)
    (folder / "kaputt.pdf").write_bytes(b"%PDF-1.4 kaputt")
    (folder / "archiv.zip").write_bytes(b"PK\x03\x04")
    (folder / ".DS_Store").write_bytes(b"x")
    return folder


# ------------------------------------------------------------ ingest

def test_ingest_is_tagged_contained_and_idempotent(session, tmp_path,
                                                   monkeypatch):
    import app.capture as capture_mod
    folder = sample_folder(tmp_path)
    name = batch_name()
    real_submit = capture_mod.submit_capture

    def flaky(session_, **kwargs):
        if kwargs["files"] and kwargs["files"][0].name == "kaputt.pdf":
            raise RuntimeError("Parser explodiert")
        return real_submit(session_, **kwargs)

    monkeypatch.setattr(capture_mod, "submit_capture", flaky)
    dispatched = []
    summary = diagnostic.ingest_folder(SessionLocal, folder, name,
                                       dispatch=dispatched.append)
    status = {line.file: line.status for line in summary.lines}
    assert status == {"anfrage.eml": "created", "archiv.zip": "uebersprungen",
                      "foto.png": "created", "kaputt.pdf": "fehler",
                      "notiz.txt": "created", "tabelle.csv": "created"}
    assert "Parser explodiert" in [ln for ln in summary.lines
                                   if ln.file == "kaputt.pdf"][0].note
    assert len(dispatched) == 4

    batch = diagnostic.get_batch(session, name)
    inquiries = diagnostic.batch_inquiries(session, batch)
    assert len(inquiries) == 4
    note = session.execute(select(InboundMessage).join(Inquiry).where(
        Inquiry.diagnostic_batch_id == batch.id,
        InboundMessage.subject == f"Diagnose {name}: notiz.txt")
    ).scalar_one()
    assert note.channel == "capture"
    assert "Absperrklappen DN65" in note.body_text
    eml = session.execute(select(InboundMessage).join(Inquiry).where(
        Inquiry.diagnostic_batch_id == batch.id,
        InboundMessage.subject == f"Diagnose {name}: anfrage.eml")
    ).scalar_one()
    assert eml.attachments[0]["name"] == "anfrage.eml"
    genesis = session.execute(select(InquiryEvent).where(
        InquiryEvent.inquiry_id == eml.inquiry_id,
        InquiryEvent.from_state.is_(None))).scalar_one()
    assert genesis.detail["captured_by"] == diagnostic.DEFAULT_ACTOR

    # re-run: nothing new, the broken file now lands
    monkeypatch.setattr(capture_mod, "submit_capture", real_submit)
    again = diagnostic.ingest_folder(SessionLocal, folder, name,
                                     dispatch=lambda r: None)
    status = {line.file: line.status for line in again.lines}
    assert [status[f] for f in ("anfrage.eml", "notiz.txt", "tabelle.csv",
                                "foto.png")] == ["bereits"] * 4
    assert status["kaputt.pdf"] == "created"
    session.expire_all()
    assert len(diagnostic.batch_inquiries(session, batch)) == 5

    # another batch with the same samples gets its own inquiries
    other = diagnostic.ingest_folder(SessionLocal, folder, batch_name(),
                                     dispatch=lambda r: None)
    assert other.count("created") == 5


def test_a_finished_batch_takes_no_new_samples(session, tmp_path):
    name = batch_name()
    session.add(DiagnosticBatch(name=name,
                                report_date=datetime.now(timezone.utc),
                                purge_after=datetime.now(timezone.utc)
                                + timedelta(days=30)))
    session.commit()
    try:
        with pytest.raises(diagnostic.DiagnosticError):
            diagnostic.ingest_folder(SessionLocal, sample_folder(tmp_path),
                                     name, dispatch=lambda r: None)
    finally:
        batch = diagnostic.get_batch(session, name)
        batch.purged_at = datetime.now(timezone.utc)   # keep the job away
        session.commit()


def test_diagnose_mail_never_reaches_smtp(session, raw, monkeypatch):
    monkeypatch.setattr(settings, "smtp_host", "smtp.kunde-live.example")
    monkeypatch.setattr(settings, "smtp_user", "angebote@firma.example")
    monkeypatch.setattr(mailer_mod.smtplib, "SMTP", NoSMTP)
    batch = DiagnosticBatch(name=batch_name())
    session.add(batch)
    session.flush()
    sample = create_inquiry(session, actor="worker:test",
                            sender_email="kunde@example.com")
    sample.diagnostic_batch_id = batch.id
    normal = create_inquiry(session, actor="worker:test",
                            sender_email="kunde@example.com")
    session.flush()
    mailer_mod.send_quote_email(session, sample, "Ihr Angebot", "x")
    (sunk,) = (raw / mailsink.DEFAULT_DIR).glob("*_quote_*.eml")
    assert str(sample.id) in sunk.read_text(encoding="utf-8")
    assert mailer_mod.mail_enabled(sample)
    with pytest.raises(mailer_mod.MailerConnectFailed):
        mailer_mod.send_quote_email(session, normal, "Ihr Angebot", "x")
    # the outbox lists forced mail even while the sink itself is off
    assert [r["inquiry_id"] for r in mailsink.list_mails()] == \
        [str(sample.id)]


# ------------------------------------------------------------ labeling

def reviewed_batch(session):
    """A batch with one inquiry, two extracted positions, a draft in
    review and one reviewer correction."""
    batch = DiagnosticBatch(name=batch_name())
    session.add(batch)
    session.flush()
    inquiry = create_inquiry(session, actor="worker:test",
                             sender_email="kunde@example.com")
    inquiry.diagnostic_batch_id = batch.id
    session.add(InboundMessage(
        inquiry_id=inquiry.id, channel="capture",
        subject=f"Diagnose {batch.name}: anfrage.eml",
        body_text="4 Kugelhähne DN25 PN16 AG; 2 Klappen DN65 PN16 GGG40",
        message_id_header=f"<capture-{uuid.uuid4().hex}@capture.invalid>"))
    one = Position(inquiry_id=inquiry.id, line_no=1, quantity=4, unit="Stk",
                   product_family="kugelhahn",
                   specs={"dn": 25, "pn": 40, "werkstoff": "1.4408"},
                   confidence={"dn": 0.97, "pn": 0.6, "werkstoff": 0.7})
    two = Position(inquiry_id=inquiry.id, line_no=2, quantity=2, unit="Stk",
                   product_family="absperrklappe",
                   specs={"dn": 65, "pn": 16, "werkstoff": "GGG40"},
                   confidence={"dn": 0.95, "pn": 0.9, "werkstoff": 0.92})
    session.add_all([one, two])
    for to in (S.PARSING, S.EXTRACTING, S.GAP_CHECK, S.MATCHING, S.PRICING,
               S.IN_REVIEW):
        transition(session, inquiry, to, actor="worker:test")
    session.flush()
    session.add(Correction(inquiry_id=inquiry.id, entity="position",
                           record_id=two.id, field="medium", old_value=None,
                           new_value="Wasser", actor="chef@example.com",
                           stage="in_review"))
    session.flush()
    return batch, inquiry, one, two


LABELS = {
    # (line_no, field): (korrekt?, richtiger Wert)
    (1, "product_family"): ("j", None),
    (1, "quantity"): ("j", None),
    (1, "dn"): ("j", None),
    (1, "pn"): ("n", "PN 16"),            # wrong
    (1, "werkstoff"): ("n", None),        # invented
    (1, "anschluss"): ("n", "AG"),        # missed
    (1, "medium"): ("j", None),           # correctly absent
    (2, "product_family"): ("j", None),
    (2, "quantity"): ("n", "2 Stück"),    # right after normalization
    (2, "dn"): ("n", "DN 65"),            # right after normalization
    (2, "pn"): ("j", None),
    (2, "werkstoff"): ("J", None),
    (2, "anschluss"): ("j", None),
    (2, "medium"): ("j", None),           # reviewer-edited: excluded
    (2, "liefertermin"): ("j", None),
    (2, "temperatur"): ("j", None),
}


def label(workbook: bytes, positions: dict, missing: int) -> io.BytesIO:
    book = openpyxl.load_workbook(io.BytesIO(workbook))
    sheet = book[diagnostic.FIELDS_SHEET]
    header = [c.value for c in sheet[1]]
    col = {h: header.index(h) for h in header}
    for row in sheet.iter_rows(min_row=2):
        line_no = positions[row[col["position_id"]].value]
        verdict = LABELS.get((line_no, row[col["feld_key"]].value))
        if verdict:
            row[col["korrekt? (j/n)"]].value = verdict[0]
            row[col["richtiger Wert"]].value = verdict[1]
    inquiries = book[diagnostic.INQUIRIES_SHEET]
    inquiries.cell(row=2, column=5).value = missing
    out = io.BytesIO()
    book.save(out)
    out.seek(0)
    return out


def test_export_and_score_follow_the_ratified_rules(session, tmp_path):
    batch, inquiry, one, two = reviewed_batch(session)
    data = diagnostic.export_workbook(session, batch)
    book = openpyxl.load_workbook(io.BytesIO(data))
    assert book.sheetnames == ["Anleitung", "Felder", "Anfragen"]
    rows = list(book["Felder"].iter_rows(values_only=True))
    assert tuple(rows[0]) == diagnostic.FIELD_HEADERS
    assert len(rows) - 1 == 2 * len(diagnostic.LABEL_FIELDS)
    by_key = {(r[9], r[10]): r for r in rows[1:]}
    assert by_key[(str(one.id), "dn")][4] == "25"
    assert by_key[(str(one.id), "dn")][5] == pytest.approx(0.97)
    assert by_key[(str(one.id), "quantity")][4] == "4 Stk"
    assert by_key[(str(two.id), "medium")][8] == "ja"     # edited

    labeled = tmp_path / "bewertet.xlsx"
    labeled.write_bytes(label(data, {str(one.id): 1, str(two.id): 2},
                              missing=1).getvalue())
    report = diagnostic.score(session, batch, labeled)

    fields = report["fields"]
    assert (fields["dn"]["correct"], fields["dn"]["total"]) == (2, 2)
    assert (fields["pn"]["correct"], fields["pn"]["total"]) == (1, 2)
    assert (fields["werkstoff"]["correct"], fields["werkstoff"]["total"],
            fields["werkstoff"]["hallucinated"]) == (1, 1, 1)
    assert (fields["quantity"]["correct"], fields["quantity"]["total"]) \
        == (2, 2)
    assert (fields["anschluss"]["correct"], fields["anschluss"]["total"]) \
        == (0, 1)
    assert "medium" not in fields                 # absent + edited: unscored
    assert report["overall"] == {"correct": 8, "total": 10,
                                 "accuracy": 0.8, "hallucinated": 1}
    assert report["unlabeled_rows"] == 2          # line 1 liefertermin/temp
    assert report["changed_rows"] == 1
    assert report["positions_missing"] == 1
    # the engine asks for anschluss (stated, just not read) = over-ask;
    # it never asks for werkstoff (invented, really absent) = under-ask
    assert report["gaps"] == {"asked_correct": 0, "over_asked": 1,
                              "under_asked": 1, "expected": 1,
                              "recall": 0.0}
    assert report["calibration"]["records"] == 6
    assert report["time_to_draft"]["drafted"] == 1
    assert report["final"] is False and report["purge_after"] is None
    json.dumps(report)                            # JSON-serializable

    final = diagnostic.finalize(session, batch, report)
    assert final["final"] is True
    assert batch.purge_after - batch.report_date == timedelta(days=30)
    with pytest.raises(diagnostic.DiagnosticError):
        diagnostic.finalize(session, batch, report)          # once only
    pdf = diagnostic.report_pdf(final)
    assert pdf.startswith(b"%PDF")


def _pdf_text(pdf: bytes) -> str:
    import pdfplumber
    with pdfplumber.open(io.BytesIO(pdf)) as document:
        return " ".join(page.extract_text() or "" for page in document.pages)


def test_report_promises_only_what_the_purge_keeps(session, raw,
                                                    tmp_path):
    """Review find: the prospect's PDF said 'werden am <Datum> gelöscht',
    but only the WEEKLY run purged — up to a week after that date. The
    report now names the planned date (a one-shot job at purge_after)
    and, as the promise, the latest date the weekly backstop keeps."""
    from zoneinfo import ZoneInfo

    from app.workers.followup import REDACTION_INTERVAL
    vienna = ZoneInfo("Europe/Vienna")
    batch, *_ = reviewed_batch(session)
    unlabeled = tmp_path / "leer.xlsx"
    unlabeled.write_bytes(diagnostic.export_workbook(session, batch))
    report = diagnostic.finalize(
        session, batch, diagnostic.score(session, batch, unlabeled),
        now=datetime(2026, 9, 1, 21, 30, tzinfo=timezone.utc))
    latest = datetime.fromisoformat(report["purge_latest"])
    assert latest >= batch.purge_after + REDACTION_INTERVAL
    text = " ".join(_pdf_text(diagnostic.report_pdf(report)).split())
    planned = batch.purge_after.astimezone(vienna)
    assert f"geplant am {planned:%d.%m.%Y}" in text
    assert f"spätestens am {latest.astimezone(vienna):%d.%m.%Y}" in text
    assert "werden am" not in text



def test_score_refuses_foreign_positions_and_bad_verdicts(session,
                                                          tmp_path):
    batch, inquiry, one, two = reviewed_batch(session)
    data = diagnostic.export_workbook(session, batch)
    book = openpyxl.load_workbook(io.BytesIO(data))
    sheet = book[diagnostic.FIELDS_SHEET]
    sheet.cell(row=2, column=10).value = str(uuid.uuid4())
    sheet.cell(row=3, column=7).value = "vielleicht"
    path = tmp_path / "falsch.xlsx"
    book.save(path)
    with pytest.raises(diagnostic.DiagnosticError, match="nur j oder n"):
        diagnostic.score(session, batch, path)
    sheet.cell(row=3, column=7).value = "j"
    book.save(path)
    report = diagnostic.score(session, batch, path)
    assert any("unbekannter Position" in e for e in report["label_errors"])


# ------------------------------------------------------------ purge

def _purgeable(session, raw, when):
    batch, inquiry, one, two = reviewed_batch(session)
    raw_file = raw / "eml" / f"{uuid.uuid4().hex}.eml"
    raw_file.parent.mkdir(parents=True, exist_ok=True)
    raw_file.write_text("Von: kunde@example.com", encoding="utf-8")
    message = session.execute(select(InboundMessage).where(
        InboundMessage.inquiry_id == inquiry.id)).scalar_one()
    message.raw_uri = str(raw_file)
    mail = mailer_mod._deliver("kunde@example.com", "Rückfrage", "x",
                               kind="clarification", inquiry_id=inquiry.id,
                               force_sink=True)
    batch.report_date = when - timedelta(days=30)
    batch.purge_after = when
    session.commit()
    return batch, inquiry, message, raw_file, mail


def test_purge_is_the_art17_path_for_every_sample(session, raw):
    batch, inquiry, message, raw_file, _ = _purgeable(
        session, raw, datetime.now(timezone.utc) + timedelta(days=30))
    stats = diagnostic.purge_batch(session, batch)
    session.commit()
    assert stats == {"inquiries": 1, "failed": 0, "errors": []}
    session.expire_all()
    assert session.get(DiagnosticBatch, batch.id).purged_at is not None
    assert session.get(InboundMessage, message.id).body_text is None
    assert session.get(Inquiry, inquiry.id).sender_email is None
    assert all(p.free_text is None for p in session.execute(select(
        Position).where(Position.inquiry_id == inquiry.id)).scalars())
    assert not raw_file.exists()
    assert list((raw / mailsink.DEFAULT_DIR).glob("*.eml")) == []
    with pytest.raises(diagnostic.DiagnosticError):
        diagnostic.export_workbook(session, batch)


def test_weekly_job_purges_only_batches_past_their_date(session, raw):
    from app.redaction import retention_scrub
    now = datetime.now(timezone.utc)
    due, due_inquiry, due_message, _, _ = _purgeable(
        session, raw, now - timedelta(days=1))
    later, later_inquiry, later_message, later_file, _ = _purgeable(
        session, raw, now + timedelta(days=5))
    try:
        stats = retention_scrub(session, now)
        session.commit()
        assert stats["diagnostic_batches"] >= 1
        session.expire_all()
        assert session.get(DiagnosticBatch, due.id).purged_at is not None
        assert session.get(InboundMessage, due_message.id).body_text is None
        assert session.get(DiagnosticBatch, later.id).purged_at is None
        assert session.get(InboundMessage,
                           later_message.id).body_text is not None
        assert later_file.exists()
    finally:
        # never leave a pending batch for another test's scrub
        batch = session.get(DiagnosticBatch, later.id)
        batch.purged_at = now
        session.commit()


def test_one_shot_job_purges_on_the_date(session, raw):
    """The job --final arms at purge_after: purges a due batch, leaves a
    not-yet-due or already purged one alone (idempotent)."""
    from app.workers.followup import diagnostic_purge_job
    now = datetime.now(timezone.utc)
    due, _, due_message, due_file, _ = _purgeable(
        session, raw, now - timedelta(seconds=30))
    early, _, early_message, early_file, _ = _purgeable(
        session, raw, now + timedelta(days=2))
    try:
        assert "1 purged" in diagnostic_purge_job(str(due.id))
        assert "nothing due" in diagnostic_purge_job(str(due.id))
        assert "nothing due" in diagnostic_purge_job(str(early.id))
        session.expire_all()
        assert session.get(DiagnosticBatch, due.id).purged_at is not None
        assert session.get(InboundMessage, due_message.id).body_text is None
        assert not due_file.exists()
        assert session.get(DiagnosticBatch, early.id).purged_at is None
        assert early_file.exists()
    finally:
        batch = session.get(DiagnosticBatch, early.id)
        batch.purged_at = now
        session.commit()


def test_cli_round_trip(session, tmp_path, capsys, monkeypatch):
    import app.workers.intake as intake_worker
    import app.workers.queue as queue
    from scripts.diagnostic import main
    monkeypatch.setattr(intake_worker, "dispatch", lambda result: None)
    armed = []
    monkeypatch.setattr(queue, "enqueue_at", lambda stage, when, func, *a,
                        **k: armed.append((stage, when, func.__name__, a)))
    folder = tmp_path / "cli"
    folder.mkdir()
    (folder / "anfrage.txt").write_text("3 Kugelhähne DN20", "utf-8")
    name = batch_name()
    assert main(["ingest", str(folder), "--batch", name]) == 0
    assert "1 neu" in capsys.readouterr().out
    out = tmp_path / "bewertung.xlsx"
    assert main(["export", name, str(out)]) == 0
    assert out.exists()
    assert main(["score", name, str(out), "--final",
                 "--out", str(tmp_path / "bericht")]) == 0
    printed = capsys.readouterr().out
    assert "Abschlussbericht" in printed and "eingeplant" in printed
    with SessionLocal() as check:
        batch = diagnostic.get_batch(check, name)
        assert armed == [("followup", batch.purge_after
                          + timedelta(minutes=1), "diagnostic_purge_job",
                          (str(batch.id),))]
    stem = tmp_path / "bericht" / f"diagnose_{name}"
    assert Path(f"{stem}.pdf").exists() and Path(f"{stem}.json").exists()
    assert main(["score", name, str(out), "--final"]) == 2   # once only
    assert main(["purge", name]) == 0
    assert main(["list"]) == 0
    assert f"{name}: 1 Anfrage(n), gelöscht" in capsys.readouterr().out
    assert main(["export", name, str(out)]) == 2
