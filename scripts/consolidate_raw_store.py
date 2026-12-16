"""One-time raw-store consolidation (S7e). Run on the HOST from the
repo root, AFTER the dev compose switched to the bind mount:

    python -m scripts.consolidate_raw_store --legacy-root E:/data/raw
    python -m scripts.consolidate_raw_store --refs-only    # rewrite DB
                                                           # refs only

Two operations:
  1. FILE MIGRATION: copy everything under each --legacy-root into the
     canonical root (RAW_STORE_PATH resolved from THIS process's view;
     for the host that is the repo ./raw_store bind). Existing targets
     are never overwritten (first writer wins — archives are
     immutable).
  2. REF REWRITE: every absolute raw_ref/eforms_ref/local_path/raw_uri/
     request_uri whose tail lies under a known marker (raw_store/,
     data/raw/) becomes the RELATIVE tail. Attachment JSONB uris ride
     along. Idempotent: relative refs are left untouched.
"""

import argparse
import shutil
from pathlib import Path

from sqlalchemy import select

from app import rawstore
from app.db import SessionLocal
from app.models import InboundMessage, LlmCall, TenderDocument, TenderNotice


def _migrate_files(legacy_root: Path, canonical: Path) -> int:
    moved = 0
    if not legacy_root.exists():
        print(f"  {legacy_root}: nicht vorhanden, übersprungen")
        return 0
    for source in legacy_root.rglob("*"):
        if not source.is_file():
            continue
        relative = source.relative_to(legacy_root)
        target = canonical / relative
        if target.exists():
            continue                    # first writer wins
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, target)
        moved += 1
    print(f"  {legacy_root}: {moved} Dateien übernommen")
    return moved


def _relative_tail(ref: str | None, label: str) -> str | None:
    """The relative ref to write for a rooted legacy ref, or None to keep
    it. Only rewrites when the file actually EXISTS under the canonical
    root — a blind rewrite silently orphans files that were never
    migrated (review find)."""
    if not ref or not rawstore._is_rooted(ref):
        return None
    tail = rawstore._tail_after_marker(ref)
    if not tail:
        return None
    if (rawstore.root() / tail).exists():
        return tail
    print(f"  WARNUNG {label}: {tail} fehlt unter dem Root — "
          f"Ref bleibt absolut, Datei-Migration prüfen")
    return None


def _relativize_column(session, model, column_name: str) -> int:
    changed = 0
    column = getattr(model, column_name)
    for row in session.execute(select(model).where(
            column.is_not(None))).scalars():
        tail = _relative_tail(getattr(row, column_name),
                              f"{model.__tablename__}.{column_name}")
        if tail:
            setattr(row, column_name, tail)
            changed += 1
    return changed


def _relativize_attachments(session) -> int:
    """Attachment refs inside the JSONB list. Two old holes closed:
    Path.is_absolute() calls the container's '/data/raw/...' relative on
    Windows (the exact gap rawstore._is_rooted exists for), so a host run
    skipped every old ref; and parsed_uri (workers/parsing.py) was never
    healed at all, only uri. Same existence check as the columns."""
    changed = 0
    for message in session.execute(select(InboundMessage).where(
            InboundMessage.attachments.is_not(None))).scalars():
        new_attachments = []
        touched = False
        for attachment in message.attachments or []:
            for key in ("uri", "parsed_uri"):
                tail = _relative_tail(attachment.get(key),
                                      f"inbound_message.attachments.{key}")
                if tail:
                    attachment = {**attachment, key: tail}
                    touched = True
            new_attachments.append(attachment)
        if touched:
            message.attachments = new_attachments
            changed += 1
    return changed


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--legacy-root", action="append", default=[],
                    help="mehrfach; Quelle für die Datei-Migration")
    ap.add_argument("--refs-only", action="store_true")
    args = ap.parse_args()

    canonical = rawstore.root()
    canonical.mkdir(parents=True, exist_ok=True)
    print(f"kanonischer Root: {canonical.resolve()}")

    if not args.refs_only:
        for legacy in args.legacy_root:
            _migrate_files(Path(legacy), canonical)

    session = SessionLocal()
    try:
        stats = {
            "tender_notice.raw_ref": _relativize_column(
                session, TenderNotice, "raw_ref"),
            "tender_notice.eforms_ref": _relativize_column(
                session, TenderNotice, "eforms_ref"),
            "tender_document.local_path": _relativize_column(
                session, TenderDocument, "local_path"),
            "inbound_message.raw_uri": _relativize_column(
                session, InboundMessage, "raw_uri"),
            "llm_call.request_uri": _relativize_column(
                session, LlmCall, "request_uri"),
        }
        stats["inbound_message.attachments"] = \
            _relativize_attachments(session)
        session.commit()
        print("Ref-Umschreibung:", stats)
    finally:
        session.close()
