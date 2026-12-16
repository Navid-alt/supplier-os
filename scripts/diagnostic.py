"""The Diagnose on the demo box (app/diagnostic.py).

    python -m scripts.diagnostic ingest <ordner> --batch <name> [--actor wer]
    python -m scripts.diagnostic export <name> <bewertung.xlsx>
    python -m scripts.diagnostic score <name> <bewertung.xlsx> [--final] [--out ordner]
    python -m scripts.diagnostic purge <name>
    python -m scripts.diagnostic list

ingest: every loose sample file (.eml .pdf .xlsx .xls .csv .docx images
.txt) becomes one capture, tagged with the batch — per-file containment,
a summary at the end; re-running is idempotent. The pipeline (worker)
processes them like any inquiry; their mail never leaves the box.
export: the labeling workbook (one row per position x field).
score: the labeled workbook -> diagnose_<name>.json + diagnose_<name>.pdf
('Gemessene Ausgangslage'); --final records the report date and
schedules the purge 30 days later (the weekly redaction job runs it).
purge: the Art.-17 purge of every sample of the batch, now.

Files OUTSIDE the box (the sample folder, the workbooks, the report)
are the operator's to delete — the purge covers what the box holds.
"""

import argparse
import json
import sys
from pathlib import Path

from app.db import SessionLocal


def _fail(message: str) -> int:
    print(f"FEHLER: {message}", file=sys.stderr)
    return 2


def cmd_ingest(args) -> int:
    from app.diagnostic import DiagnosticError, ingest_folder
    try:
        summary = ingest_folder(SessionLocal, Path(args.folder), args.batch,
                                actor=args.actor)
    except DiagnosticError as exc:
        return _fail(str(exc))
    for line in summary.lines:
        target = f" -> {line.inquiry_id[:8]}" if line.inquiry_id else ""
        note = f"  ({line.note})" if line.note else ""
        print(f"{line.status:13} {line.file}{target}{note}")
    print(f"\nDiagnose {summary.batch}: {summary.count('created')} neu, "
          f"{summary.count('bereits')} bereits erfasst, "
          f"{summary.count('uebersprungen')} übersprungen, "
          f"{summary.count('fehler')} Fehler")
    return 1 if summary.count("fehler") else 0


def cmd_export(args) -> int:
    from app.diagnostic import DiagnosticError, export_workbook, get_batch
    session = SessionLocal()
    try:
        try:
            data = export_workbook(session, get_batch(session, args.batch))
        except DiagnosticError as exc:
            return _fail(str(exc))
    finally:
        session.rollback()
        session.close()
    Path(args.out).write_bytes(data)
    print(f"Bewertungsmappe: {args.out}")
    return 0


def cmd_score(args) -> int:
    from app.diagnostic import (
        DiagnosticError,
        finalize,
        get_batch,
        report_pdf,
        schedule_purge,
        score,
    )
    session = SessionLocal()
    try:
        try:
            batch = get_batch(session, args.batch)
            report = score(session, batch, Path(args.labeled))
            if args.final:
                report = finalize(session, batch, report)
        except (DiagnosticError, OSError) as exc:
            session.rollback()
            return _fail(str(exc))
        pdf = report_pdf(report)
        out = Path(args.out or Path(args.labeled).parent)
        out.mkdir(parents=True, exist_ok=True)
        stem = "diagnose_" + "".join(c if c.isalnum() or c in "-_" else "_"
                                     for c in batch.name)
        (out / f"{stem}.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=1),
            encoding="utf-8")
        (out / f"{stem}.pdf").write_bytes(pdf)
        # the purge date is committed only once the report files exist
        session.commit()
        # the one-shot purge at the date the report names; the weekly
        # run is the backstop the report states as 'spätestens'
        scheduled = schedule_purge(batch) if report["final"] else False
    finally:
        session.close()
    overall = report["overall"]
    accuracy = (f"{overall['accuracy'] * 100:.1f} %"
                if overall["accuracy"] is not None else "—")
    print(f"Genauigkeit {accuracy} ({overall['correct']}/{overall['total']}"
          f", erfunden {overall['hallucinated']}); nicht bewertet "
          f"{report['unlabeled_rows']}, Beschriftungsfehler "
          f"{len(report['label_errors'])}")
    for problem in report["label_errors"][:20]:
        print(f"  ! {problem}")
    print(f"Bericht: {out / (stem + '.pdf')}  ·  {out / (stem + '.json')}")
    if report["final"]:
        latest = report["purge_latest"][:10]
        if scheduled:
            print(f"Abschlussbericht — Löschung der Beispieldaten am "
                  f"{report['purge_after'][:10]} eingeplant (spätestens "
                  f"{latest} durch den wöchentlichen Lauf)")
        else:
            print(f"Abschlussbericht — WARNUNG: Löschung nicht eingeplant "
                  f"(Warteschlange nicht erreichbar); der wöchentliche "
                  f"Lauf löscht ab {report['purge_after'][:10]}, "
                  f"spätestens {latest}")
    return 0


def cmd_purge(args) -> int:
    from app.diagnostic import DiagnosticError, get_batch, purge_batch
    session = SessionLocal()
    try:
        try:
            batch = get_batch(session, args.batch)
        except DiagnosticError as exc:
            return _fail(str(exc))
        stats = purge_batch(session, batch)
        session.commit()
    finally:
        session.close()
    print(f"Diagnose {args.batch}: {stats['inquiries']} Anfrage(n) "
          f"gelöscht, {stats['failed']} fehlgeschlagen")
    for error in stats["errors"]:
        print(f"  ! {error}")
    print("Außerhalb des Systems selbst löschen: Probenordner, "
          "Bewertungsmappe, Berichtsdateien.")
    return 1 if stats["failed"] else 0


def cmd_list(args) -> int:
    from sqlalchemy import func, select

    from app.models import DiagnosticBatch, Inquiry
    session = SessionLocal()
    try:
        rows = session.execute(
            select(DiagnosticBatch, func.count(Inquiry.id))
            .outerjoin(Inquiry, Inquiry.diagnostic_batch_id
                       == DiagnosticBatch.id)
            .group_by(DiagnosticBatch.id)
            .order_by(DiagnosticBatch.created_at)).all()
    finally:
        session.close()
    for batch, count in rows:
        state = ("gelöscht " + f"{batch.purged_at:%d.%m.%Y}"
                 if batch.purged_at else
                 f"Bericht {batch.report_date:%d.%m.%Y}, Löschung ab "
                 f"{batch.purge_after:%d.%m.%Y}" if batch.report_date
                 else "offen")
        print(f"{batch.name}: {count} Anfrage(n), {state}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="scripts.diagnostic")
    sub = ap.add_subparsers(dest="command", required=True)
    ing = sub.add_parser("ingest")
    ing.add_argument("folder")
    ing.add_argument("--batch", required=True)
    ing.add_argument("--actor", default="operator:diagnose",
                     help="wer erfasst (steht im Anfrage-Ereignis)")
    exp = sub.add_parser("export")
    exp.add_argument("batch")
    exp.add_argument("out")
    sc = sub.add_parser("score")
    sc.add_argument("batch")
    sc.add_argument("labeled")
    sc.add_argument("--final", action="store_true")
    sc.add_argument("--out", default=None)
    pg = sub.add_parser("purge")
    pg.add_argument("batch")
    sub.add_parser("list")
    args = ap.parse_args(argv)
    return {"ingest": cmd_ingest, "export": cmd_export, "score": cmd_score,
            "purge": cmd_purge, "list": cmd_list}[args.command](args)


if __name__ == "__main__":
    sys.exit(main())
