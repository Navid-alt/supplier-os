"""Hand-ingest a Leistungsverzeichnis file for a tender notice — the
guaranteed document path when portals sit behind registration walls: the
reviewer downloads the file, this command does the rest (parse ->
harvest -> match -> stored positions).

    python -m scripts.ingest_lv Unterlagen.x83 --notice 497798-2026
    python -m scripts.ingest_lv LV.d83 --notice <uuid> --batch <batch-id>
"""

import argparse
import pathlib
import shutil
import uuid as uuid_mod
from datetime import datetime, timezone

from sqlalchemy import select

from app.db import SessionLocal
from app.models import CatalogImportBatch, TenderDocument, TenderNotice
from app.tenders.lv import detect_format, ingest_lv

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("file", type=pathlib.Path)
    ap.add_argument("--notice", required=True,
                    help="tender notice: uuid or source_notice_id")
    ap.add_argument("--batch", help="catalog batch uuid (default: active)")
    ap.add_argument("--force", action="store_true",
                    help="ingest although the notice already has "
                         "positions from a file of the same name")
    args = ap.parse_args()

    payload = args.file.read_bytes()
    session = SessionLocal()
    local = None
    try:
        try:
            notice = session.get(TenderNotice,
                                 uuid_mod.UUID(args.notice))
        except ValueError:
            notice = session.execute(select(TenderNotice).where(
                TenderNotice.source_notice_id == args.notice)
            ).scalars().first()
        if notice is None:
            raise SystemExit(f"notice not found: {args.notice}")

        batch = None
        if args.batch:
            batch = session.get(CatalogImportBatch,
                                uuid_mod.UUID(args.batch))
            if batch is None:
                raise SystemExit(f"batch not found: {args.batch}")

        # byte-identical content is refused ALWAYS, --force included: the
        # real duplicate in the dev data (sa_sample_result.d83 on
        # 459301-2026, 62 positions stored twice) came from --force, used
        # to see the same LV matched against a second catalog batch — a
        # second document for identical bytes doubles every position.
        # --force stays for its purpose: a REVISED file under the old name
        from app.tenders.documents import same_content_document
        identical = same_content_document(session, notice.id, payload)
        if identical is not None:
            raise SystemExit(
                f"'{args.file.name}' is byte-identical to document "
                f"{identical.id} ('{identical.filename}') of this notice "
                f"— not ingested again (also not with --force). "
                f"Re-matching an ingested LV against another catalog "
                f"batch is not supported yet (tender_documents --rematch "
                f"covers never-matched positions only)")

        # re-running the command used to duplicate every position for
        # the notice (each run creates a fresh document row, and
        # ingest_lv's idempotency is per document)
        twin = session.execute(select(TenderDocument).where(
            TenderDocument.notice_id == notice.id,
            TenderDocument.kind == "file",
            TenderDocument.filename == args.file.name,
            TenderDocument.ingested_at.is_not(None),
        )).scalars().first()
        if twin is not None and not args.force:
            raise SystemExit(
                f"'{args.file.name}' was already ingested for this "
                f"notice (document {twin.id}) — pass --force to ingest "
                f"again as a new document")

        from app import rawstore
        store = rawstore.root() / "tenders" / "documents"
        store.mkdir(parents=True, exist_ok=True)
        local = store / f"{uuid_mod.uuid4().hex}-{args.file.name}"
        shutil.copyfile(args.file, local)

        document = TenderDocument(
            notice_id=notice.id, kind="file", filename=args.file.name,
            local_path=rawstore.relativize(local),
            fmt=detect_format(payload, args.file.name),
            fetched_at=datetime.now(timezone.utc),
            note="manuell eingespielt (scripts.ingest_lv)")
        session.add(document)
        session.flush()
        stats = ingest_lv(session, document, payload, batch=batch)
        if "error" in stats:
            # an unusable file must not leave a kind='file' row behind —
            # it silently satisfied lifecycle queries while carrying
            # nothing
            session.rollback()
            local.unlink(missing_ok=True)
            raise SystemExit(f"ingest failed: {stats['error']}")
        document.ingested_at = datetime.now(timezone.utc)
        session.commit()
        print(f"document {document.id} ({document.fmt}): {stats}")
    except Exception:
        session.rollback()
        if local is not None:
            local.unlink(missing_ok=True)
        raise
    finally:
        session.close()
