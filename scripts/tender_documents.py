"""Document acquisition for relevant tender competitions.

    python -m scripts.tender_documents --collect     # store links
    python -m scripts.tender_documents --download    # fetch public files
    python -m scripts.tender_documents --ingest      # parse fetched LVs
    python -m scripts.tender_documents --rematch     # match never-matched
                                                     # positions vs the
                                                     # active batch
"""

import argparse
import pathlib
from datetime import datetime, timezone

from app.db import SessionLocal

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--collect", action="store_true")
    ap.add_argument("--download", action="store_true")
    ap.add_argument("--ingest", action="store_true")
    ap.add_argument("--rematch", action="store_true")
    ap.add_argument("--eforms", action="store_true",
                    help="backfill archived eForms XML (T4 criteria "
                         "layer) for notices collected before T4")
    ap.add_argument("--limit", type=int, default=50)
    args = ap.parse_args()
    if not (args.collect or args.download or args.ingest
            or args.rematch or args.eforms):
        ap.error("pass at least one of --collect / --download / "
                 "--ingest / --rematch / --eforms")

    session = SessionLocal()
    try:
        if args.collect:
            from app.tenders.documents import collect_links
            print(f"collect: {collect_links(session, limit=args.limit)}")
        if args.eforms:
            from app.tenders.documents import collect_eforms
            print(f"eforms: {collect_eforms(session, limit=args.limit)}")
        if args.download:
            from app.tenders.documents import download_direct
            print(f"download: {download_direct(session, limit=args.limit)}")
        if args.ingest:
            from sqlalchemy import select

            from app.models import TenderDocument
            from app.tenders.lv import ingest_lv
            documents = session.execute(select(TenderDocument).where(
                TenderDocument.kind == "file",
                TenderDocument.fmt.is_not(None),
                TenderDocument.ingested_at.is_(None),
            )).scalars().all()
            from app import rawstore
            for document in documents:
                path = rawstore.resolve(document.local_path) \
                    or pathlib.Path("")
                if not path.exists():
                    # NOT marked: the raw store may be a re-mounted
                    # volume — but say so instead of skipping silently
                    print(f"ingest {document.filename}: file missing "
                          f"({document.local_path}), retried next run")
                    continue
                try:
                    stats = ingest_lv(session, document,
                                      path.read_bytes())
                    # terminal attempt — including the honest zero-
                    # position outcome (a road LV) and the unsupported-
                    # format outcome; both re-parsed forever before
                    document.ingested_at = datetime.now(timezone.utc)
                    session.commit()
                    print(f"ingest {document.filename}: {stats}")
                except Exception as exc:
                    # one broken file must not block the documents
                    # behind it (it did: the loop died on first raise)
                    session.rollback()
                    print(f"ingest {document.filename}: FAILED {exc} — "
                          f"retried next run")
        if args.rematch:
            from sqlalchemy import select

            from app.models import TenderPosition
            from app.tenders.lv import _load_products, active_batch, match_position
            batch = active_batch(session)
            if batch is None:
                raise SystemExit("no active catalog batch — nothing to "
                                 "match against")
            positions = session.execute(select(TenderPosition).where(
                TenderPosition.match_batch_id.is_(None),
                TenderPosition.product_family.is_not(None),
            )).scalars().all()
            products = _load_products(session, batch.id)
            now = datetime.now(timezone.utc)
            matched = 0
            for position in positions:
                # ONLY never-matched positions (ingested while no batch
                # was active): already-matched rows keep their pinned
                # batch and creation-time reasoning untouched
                result = match_position(
                    {"line_no": 1,
                     "product_family": position.product_family,
                     "specs": position.specs or {},
                     "free_text": " ".join(t for t in (
                         position.short_text, position.long_text) if t)},
                    products)
                position.match = [{
                    "product_id": str(c.product_id),
                    "article_no": c.article_no,
                    "score": c.score,
                    "layer": c.layer, "reasoning": c.reasoning,
                    "chosen": c.chosen} for c in result.candidates[:3]]
                position.match_batch_id = batch.id
                position.matched_at = now
                matched += 1
            session.commit()
            print(f"rematch: {matched} positions matched vs batch "
                  f"{batch.id}")
    finally:
        session.close()
