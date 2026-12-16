"""Backup retention decisions (S7c; remote pruning 2026-09-25). Pure
logic — backup.sh does the transport (find/rm locally, rsync listing +
sftp rm against the Storage Box) and asks this script WHAT to delete.

Pruning is the dangerous half of a backup. The two naive forms both
destroy the last good copy: `find -mtime +30 -delete` after a month of
failing backups deletes everything that is left, and `rsync --delete`
mirrors a possibly EMPTY local staging dir onto the only off-site copy.
So, per archive kind (db / rawstore / evidence):

  - only names backup.sh itself writes are ever considered; anything
    else (foreign files, in-flight dot-tmp uploads, typos) is kept
  - an archive is pruned only when it is older than keep_days AND at
    least min_keep NEWER archives of the same kind exist that look
    good — size above the kind's floor (a 20-byte gzip is the empty
    archive the Git-Bash path bug produced, never a good copy)
  - hence the newest min_keep good archives of a kind are never
    pruned, however old: a month of failed backups keeps the last set

Stamps come from the file NAME (backup.sh writes UTC, suffix Z), never
from remote mtimes, which a copy or restore can reset. Legacy names
without Z were box-local time; read as UTC — a few hours of skew
against a 30-day threshold.

Stdlib only: runs under any python3 on the box, or inside the api
container, without the app installed.

    python3 scripts/backup_retention.py --format plain < listing
    rsync --list-only host:dir/ | python3 scripts/backup_retention.py \\
        --format rsync

Prints the names to delete, one per line; a per-kind summary goes to
stderr for the backup log.
"""

from __future__ import annotations  # older box python3 (3.9)

import argparse
import re
import sys
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

KEEP_DAYS = 30
MIN_KEEP = 7

KIND_SUFFIX = {"db": ".sql.gz", "rawstore": ".tar.gz", "evidence": ".tar.gz"}
# smallest archive that can be a real copy: a dump without a single
# table is under 1 KiB; an empty tar.gz is 20-45 bytes
MIN_GOOD_BYTES = {"db": 1024, "rawstore": 64, "evidence": 64}

NAME = re.compile(
    r"^(?P<kind>db|rawstore|evidence)-(?P<label>[A-Za-z0-9_-]+?)-"
    r"(?P<date>\d{8})-(?P<time>\d{6})(?P<utc>Z?)"
    r"(?P<suffix>\.sql\.gz|\.tar\.gz)$")
RSYNC_LINE = re.compile(
    r"^(?P<type>[-dlpscb])[rwxsStT-]{9}\S*\s+(?P<size>[\d,.]+)\s+"
    r"\d{4}/\d{2}/\d{2}\s+\d{2}:\d{2}:\d{2}\s+(?P<name>.+)$")
PLAIN_LINE = re.compile(r"^(?P<size>\d+)\s+(?P<name>\S+)$")


@dataclass(frozen=True)
class Archive:
    name: str
    kind: str
    stamp: datetime
    size: int

    @property
    def good(self) -> bool:
        return self.size >= MIN_GOOD_BYTES[self.kind]


def parse_name(name: str, size: int) -> Archive | None:
    """An Archive for names backup.sh writes, None for anything else."""
    match = NAME.match(name)
    if not match or KIND_SUFFIX[match["kind"]] != match["suffix"]:
        return None
    try:
        stamp = datetime.strptime(
            match["date"] + match["time"], "%Y%m%d%H%M%S"
        ).replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return Archive(name, match["kind"], stamp, size)


def parse_listing(text: str, fmt: str) -> list[Archive]:
    """`plain` = '<bytes> <name>' lines (find -printf '%s %f\\n');
    `rsync` = `rsync --list-only` output (directories, links and
    unparseable lines are skipped — never deleted)."""
    pattern = RSYNC_LINE if fmt == "rsync" else PLAIN_LINE
    archives = []
    for line in text.splitlines():
        match = pattern.match(line.strip())
        if not match:
            continue
        if fmt == "rsync" and match["type"] != "-":
            continue
        size = int(re.sub(r"[,.]", "", match["size"]))
        archive = parse_name(match["name"].strip(), size)
        if archive is not None:
            archives.append(archive)
    return archives


def to_delete(archives: list[Archive], now: datetime,
              keep_days: int = KEEP_DAYS,
              min_keep: int = MIN_KEEP) -> list[str]:
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware")
    if min_keep < 1:
        # 0 would let an all-expired set prune down to nothing
        raise ValueError("min_keep must be >= 1")
    cutoff = now - timedelta(days=keep_days)
    doomed: list[str] = []
    for kind in sorted({a.kind for a in archives}):
        newest_first = sorted((a for a in archives if a.kind == kind),
                              key=lambda a: (a.stamp, a.name),
                              reverse=True)
        good_newer = 0
        for archive in newest_first:
            if archive.stamp < cutoff and good_newer >= min_keep:
                doomed.append(archive.name)
                continue
            if archive.good:
                good_newer += 1
    return sorted(doomed)


def summary(archives: list[Archive], doomed: list[str]) -> str:
    lines = []
    for kind in sorted({a.kind for a in archives}):
        of_kind = [a for a in archives if a.kind == kind]
        gone = sum(1 for a in of_kind if a.name in doomed)
        lines.append(f"  {kind}: {len(of_kind)} Archive, {gone} älter als "
                     f"Aufbewahrung gelöscht, {len(of_kind) - gone} behalten")
    return "\n".join(lines) or "  keine Backup-Archive gefunden"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--format", choices=("plain", "rsync"),
                        default="plain")
    parser.add_argument("--keep-days", type=int, default=KEEP_DAYS)
    parser.add_argument("--min-keep", type=int, default=MIN_KEEP)
    parser.add_argument("--now", help="ISO timestamp with offset (tests)")
    args = parser.parse_args(argv)
    if hasattr(sys.stderr, "reconfigure"):     # the log is UTF-8 anywhere
        sys.stderr.reconfigure(encoding="utf-8", errors="replace")
    now = (datetime.fromisoformat(args.now) if args.now
           else datetime.now(timezone.utc))
    archives = parse_listing(sys.stdin.read(), args.format)
    doomed = to_delete(archives, now, args.keep_days, args.min_keep)
    print(summary(archives, doomed), file=sys.stderr)
    for name in doomed:
        print(name)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
