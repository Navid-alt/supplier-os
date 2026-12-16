"""Shadow operation: compare the staff's actually-sent quotes with the
system's drafts (pilot playbook weeks 2-3; app/shadow.py).

    python -m scripts.shadow import export.xlsx
    python -m scripts.shadow import export.csv --mapping "inquiry_ref=Vorgang,unit_price=EP netto"
    python -m scripts.shadow import export.xlsx --sheet Angebote --force
    python -m scripts.shadow report [--from 2026-10-01] [--to 2026-10-14] [--xlsx vergleich.xlsx] [--json vergleich.json]

import: columns inquiry_ref (inquiry id, its first 8+ characters or the
Message-ID of the customer's mail) OR customer_ref + inquiry_date, plus
article_no, quantity, unit_price, sent_at. Common German/English header
names are recognised; --mapping names the rest (feld=Spaltenname, comma
separated). Rows that do not parse are listed and NOT imported; the
same file twice is refused unless --force.

report: per inquiry and in aggregate — same article, quantity equal,
unit price deviation %, lines on one side only, time-to-quote human vs
system — and every reference that matched no inquiry, with the reason.
"""

import argparse
import json
import sys
from datetime import date
from pathlib import Path

from app.db import SessionLocal


def _date_arg(text: str) -> date:
    try:
        return date.fromisoformat(text)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"Datum JJJJ-MM-TT erwartet: {text}") from exc


def _json_default(value):
    from decimal import Decimal
    if isinstance(value, Decimal):
        return str(value)
    raise TypeError(type(value).__name__)


def cmd_import(args) -> int:
    from app.shadow import ShadowImportError, import_file, parse_mapping
    session = SessionLocal()
    try:
        try:
            result = import_file(session, Path(args.file),
                                 parse_mapping(args.mapping),
                                 force=args.force, sheet=args.sheet)
        except (ShadowImportError, OSError) as exc:
            session.rollback()
            print(f"FEHLER: {exc}", file=sys.stderr)
            return 2
        session.commit()
    finally:
        session.close()
    print(f"{result.filename}: {result.imported} Zeile(n) importiert "
          f"(Lauf {result.import_run})")
    print("Spalten: " + ", ".join(f"{k} ← {v!r}"
                                  for k, v in result.columns.items()))
    if result.rejected:
        print(f"{len(result.rejected)} Zeile(n) NICHT importiert:")
        for row_no, reason in result.rejected[:50]:
            print(f"  Zeile {row_no}: {reason}")
        if len(result.rejected) > 50:
            print(f"  … und {len(result.rejected) - 50} weitere")
    return 0


def cmd_report(args) -> int:
    from app.shadow import build_report, format_text, to_xlsx
    session = SessionLocal()
    try:
        report = build_report(session, args.date_from, args.date_to)
    finally:
        session.rollback()
        session.close()
    print(format_text(report))
    if args.xlsx:
        Path(args.xlsx).write_bytes(to_xlsx(report))
        print(f"\nArbeitsmappe: {args.xlsx}")
    if args.json:
        Path(args.json).write_text(json.dumps(
            report, ensure_ascii=False, indent=1, default=_json_default),
            encoding="utf-8")
        print(f"JSON: {args.json}")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="scripts.shadow")
    sub = ap.add_subparsers(dest="command", required=True)
    imp = sub.add_parser("import", help="Export der versendeten Angebote "
                                        "einlesen")
    imp.add_argument("file")
    imp.add_argument("--mapping", default=None,
                     help="feld=Spaltenname[,…] für abweichende Kopfzeilen")
    imp.add_argument("--sheet", default=None, help="Blattname (XLSX)")
    imp.add_argument("--force", action="store_true",
                     help="dieselbe Datei erneut importieren")
    rep = sub.add_parser("report", help="Vergleich Mensch vs. System")
    rep.add_argument("--from", dest="date_from", type=_date_arg)
    rep.add_argument("--to", dest="date_to", type=_date_arg)
    rep.add_argument("--xlsx", default=None)
    rep.add_argument("--json", default=None)
    args = ap.parse_args(argv)
    return cmd_import(args) if args.command == "import" else cmd_report(args)


if __name__ == "__main__":
    sys.exit(main())
