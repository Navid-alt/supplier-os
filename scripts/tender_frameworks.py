"""Print (and optionally PDF) the expiring-frameworks report — the
sales artifact of the tender radar.

    python -m scripts.tender_frameworks
    python -m scripts.tender_frameworks --pdf frameworks.pdf
"""

import argparse

from app.db import SessionLocal
from app.tenders.frameworks import framework_report, report_lines, report_pdf

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", help="also write a German one-pager PDF")
    args = ap.parse_args()
    session = SessionLocal()
    try:
        report = framework_report(session)
    finally:
        session.close()
    for line in report_lines(report):
        print(line)
    if args.pdf:
        report_pdf(report, args.pdf)
        print(f"\nPDF geschrieben: {args.pdf}")
