"""Ingest .eml files by hand — dev testing, demos, and the forever-escape-
hatch for a one-off email that must enter the system manually.

    python -m scripts.ingest_eml path/to/mail.eml [more.eml ...]
"""

import pathlib
import sys

from app.db import SessionLocal
from app.intake import ingest_eml

if __name__ == "__main__":
    if len(sys.argv) < 2:
        sys.exit("usage: python -m scripts.ingest_eml <file.eml> [...]")
    session = SessionLocal()
    try:
        for arg in sys.argv[1:]:
            raw = pathlib.Path(arg).read_bytes()
            result = ingest_eml(session, raw)
            session.commit()
            line = f"{arg}: {result.status}  inquiry={result.inquiry_id}"
            if result.suspects:
                line += f"  DUPLICATE-SUSPECT of {result.suspects}"
            try:
                if result.status == "created":
                    from app.workers.intake import _enqueue_parsing
                    _enqueue_parsing(result.inquiry_id)
                    line += "  -> parsing enqueued"
                elif result.resumed:
                    from app.workers.intake import _enqueue_extraction
                    _enqueue_extraction(result.inquiry_id)
                    line += "  -> re-extraction enqueued"
                elif result.status == "attached":
                    from app.workers.classify import enqueue_reply_classification
                    if enqueue_reply_classification(result.message_id):
                        line += "  -> reply classification enqueued"
            except Exception as e:
                line += f"  (queue unavailable: {type(e).__name__})"
            print(line)
    finally:
        session.close()
