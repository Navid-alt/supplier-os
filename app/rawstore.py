"""Raw-store path discipline (S7e, ratified 2026-08-09).

The lesson, learned three times: absolute paths in DB rows tie the
data to ONE machine's filesystem layout. From now on every stored ref
(raw_ref, raw_uri, request_uri, local_path, eforms_ref, attachment
uris) is RELATIVE to RAW_STORE_PATH — the same row resolves correctly
on the host, in the container, and after a restore onto a new box.

  relativize(path) -> str   store this, never an absolute path
  resolve(ref) -> Path      read through this, never Path(ref) directly

Legacy absolute refs (pre-S7e rows) still resolve: an absolute ref is
returned as-is when it exists, else its tail beyond any known legacy
root is re-tried under the current root — the consolidation script
(scripts.consolidate_raw_store) rewrites them permanently."""

import logging
import re as _re
from pathlib import Path

from app.config import settings

logger = logging.getLogger(__name__)

# path fragments that identify a legacy root inside an absolute ref;
# everything after the fragment is the relative part
_LEGACY_MARKERS = ("raw_store", "data/raw", "data\\raw")


def root() -> Path:
    return Path(settings.raw_store_path)


def relativize(path: Path | str) -> str:
    """Absolute path under the current root -> the relative ref to
    store (forward slashes — portable across host/container). A path
    OUTSIDE the root is stored absolute — loudly, because it violates
    the S7e rule and will not survive a box move."""
    path = Path(path)
    try:
        relative = path.relative_to(root())
    except ValueError:
        logger.warning(
            "rawstore: WARNUNG — Pfad außerhalb des Roots wird absolut "
            "gespeichert: %s",
            path,
        )
        return str(path).replace("\\", "/")
    return str(relative).replace("\\", "/")


def _tail_after_marker(ref: str) -> str | None:
    normalized = ref.replace("\\", "/")
    for marker in ("raw_store/", "data/raw/"):
        idx = normalized.find(marker)
        if idx >= 0:
            return normalized[idx + len(marker):]
    return None


_DRIVE_RE = _re.compile(r"^[A-Za-z]:[/\\]")


def _is_rooted(ref: str) -> bool:
    """Absolute in ANY convention — the drive-less '/data/raw/…' a
    container path becomes on Windows AND the 'E:/…' a host path
    becomes on Linux (each platform's pathlib calls the other's
    absolute form relative; joining it silently replaces the root)."""
    return (Path(ref).is_absolute() or ref.startswith(("/", "\\"))
            or bool(_DRIVE_RE.match(ref)))


def resolve(ref: str | None) -> Path | None:
    """A stored ref -> the Path to read. None in, None out."""
    if not ref:
        return None
    if not _is_rooted(ref):
        return root() / ref
    path = Path(ref)
    if path.exists():
        return path
    tail = _tail_after_marker(ref)
    if tail:
        candidate = root() / tail
        if candidate.exists():
            return candidate
    return path     # missing either way — caller handles visibility


# ------------------------------------ files written for an open transaction

_PENDING = "rawstore_pending"


def discard_unless_committed(session, *refs) -> None:
    """Register files written for rows of `session`'s open transaction.

    Raw files are written BEFORE the commit (a committed row without its
    file would be worse). A transaction that never commits — the loser of
    a double-submit race, a job that fails after archiving, any rollback
    — used to leave them behind: customer content no row points at, so
    outside every retention scrub and Art.-17 purge (review find: the
    capture route's losing double-click kept the phone note and the
    WhatsApp screenshot forever). A registered file is deleted when the
    transaction it was written in — or the savepoint — ends without a
    commit; a savepoint that is released hands its files to its parent.
    """
    if session is None:
        return
    paths = [resolve(ref) for ref in refs if ref]
    paths = [p for p in paths if p is not None]
    if not paths:
        return
    session.connection()        # autobegin: there is a transaction now
    transaction = (session.get_nested_transaction()
                   or session.get_transaction())
    session.info.setdefault(_PENDING, {}).setdefault(
        transaction, []).extend(paths)


def _after_commit(session) -> None:
    pending = session.info.get(_PENDING)
    if not pending:
        return
    transaction = (session.get_nested_transaction()
                   or session.get_transaction())
    files = pending.pop(transaction, None)
    if files and transaction is not None and transaction.nested:
        # a released savepoint: the files now live or die with the parent
        pending.setdefault(transaction.parent, []).extend(files)


def _after_transaction_end(session, transaction) -> None:
    pending = session.info.get(_PENDING)
    if not pending:
        return
    for path in pending.pop(transaction, ()):
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning(
                "rawstore: WARNUNG — %s nach Rollback nicht löschbar: %s",
                path, exc,
            )


def _install_listeners() -> None:
    from sqlalchemy import event
    from sqlalchemy.orm import Session
    if not event.contains(Session, "after_commit", _after_commit):
        event.listen(Session, "after_commit", _after_commit)
        event.listen(Session, "after_transaction_end",
                     _after_transaction_end)


_install_listeners()
