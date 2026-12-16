"""Evidence library upkeep (E2): which Nachweise are valid, expire soon,
have expired, are not yet valid, or were replaced — the one status
vocabulary the CLI list, GET /evidence, the desk page and the daily
chain's summary all read. Computed at call time from evidence_item rows
(reports read rows, they never cache); nothing here writes.

Deliberately separate from the matcher: the matcher asks "does THIS row
cover THAT demand at the deadline", this module asks "is the library
itself current" — an expiring ISO certificate is worth a warning before
any tender demands it."""

from datetime import datetime, timedelta, timezone
from pathlib import Path

from sqlalchemy import select

from app.config import settings
from app.models import EvidenceItem
from app.time_utils import VIENNA
from app.time_utils import vienna_day_iso as _day

GUELTIG = "gültig"
BALD = "läuft bald ab"
ABGELAUFEN = "abgelaufen"
NOCH_NICHT = "noch nicht gültig"
ERSETZT = "ersetzt"
# most urgent first — the order every listing sorts by
STATUS_ORDER = (ABGELAUFEN, BALD, NOCH_NICHT, GUELTIG, ERSETZT)
_NEVER = datetime.max.replace(tzinfo=timezone.utc)

# Demo evidence (scripts/demo_tender.py: fictional certificates for the
# demo video, attributes demo=true) is valid for the matcher — the demo
# must show 'gedeckt' — but every place a human could hand it to a
# buyer names it for what it is: the Nachweis-Check marks it, the
# package assembly copies it only under DEMO_FILE_PREFIX and records a
# gap, so a package holding a demo item can never pass the ready gate.
DEMO_MARK = "DEMO-Nachweis — nicht einreichen"
DEMO_FILE_PREFIX = "DEMO-NICHT-EINREICHEN_"


def is_demo_evidence(item: EvidenceItem | None) -> bool:
    return item is not None and (item.attributes or {}).get("demo") is True


def validity_status(item: EvidenceItem, now: datetime, soon_days: int,
                    replaced: bool = False) -> tuple[str, str]:
    """(status, German detail). A replaced row is history whatever its
    dates say; expiry is checked before 'not yet valid' because an
    expired row needs action and a future row only needs patience."""
    if replaced:
        return ERSETZT, "durch einen neueren Eintrag ersetzt"
    if item.valid_until is not None and item.valid_until < now:
        return ABGELAUFEN, f"abgelaufen seit {_day(item.valid_until)}"
    if item.valid_from is not None and item.valid_from > now:
        return NOCH_NICHT, f"gültig ab {_day(item.valid_from)}"
    if item.valid_until is not None:
        days = (item.valid_until - now).days
        if item.valid_until <= now + timedelta(days=soon_days):
            return BALD, (f"läuft am {_day(item.valid_until)} ab "
                          f"(in {days} Tag(en)) — Erneuerung anstoßen")
        return GUELTIG, f"gültig bis {_day(item.valid_until)}"
    if item.issued_at is not None:
        # no expiry on the document itself (extracts, declarations):
        # its AGE is what tenders judge ('nicht älter als 3 Monate')
        age = (now - item.issued_at).days
        return GUELTIG, (f"ohne Ablaufdatum — ausgestellt "
                         f"{_day(item.issued_at)} (vor {age} Tag(en))")
    return GUELTIG, "ohne Ablaufdatum"


def library_overview(session, now: datetime | None = None,
                     soon_days: int | None = None,
                     include_replaced: bool = True) -> dict:
    """Every evidence row with its validity status, most urgent first.
    Contact persons and free-text notes stay out (personal data — the
    desk needs to know THAT a reference has a contact, not who)."""
    now = now or datetime.now(timezone.utc)
    soon_days = settings.evidence_expiry_warn_days \
        if soon_days is None else soon_days
    rows = session.execute(select(EvidenceItem).order_by(
        EvidenceItem.created_at, EvidenceItem.id)).scalars().all()
    # old id -> its renewal (the replaces fork is schema-forbidden, so
    # this map is unambiguous)
    replaced_by = {row.replaces: row.id for row in rows if row.replaces}
    keyed = []
    for item in rows:
        is_replaced = item.id in replaced_by
        if is_replaced and not include_replaced:
            continue
        status, detail = validity_status(item, now, soon_days, is_replaced)
        # most urgent first, then soonest expiry — sorted on the real
        # datetimes, never on their ISO strings
        key = (STATUS_ORDER.index(status),
               item.valid_until or _NEVER, item.kind, item.title,
               str(item.id))
        keyed.append((key, {
            "id": str(item.id), "kind": item.kind, "title": item.title,
            "issuer": item.issuer,
            "valid_from": (item.valid_from.isoformat()
                           if item.valid_from else None),
            "valid_until": (item.valid_until.isoformat()
                            if item.valid_until else None),
            "issued_at": (item.issued_at.isoformat()
                          if item.issued_at else None),
            "status": status, "status_detail": detail,
            "replaces": str(item.replaces) if item.replaces else None,
            "replaced_by": (str(replaced_by[item.id])
                            if item.id in replaced_by else None),
            # evidence files live under the box's evidence/ dir, resolved
            # like the package assembly resolves them — a missing file is
            # a package gap later, so the desk sees it now
            "file_name": Path(item.file_path).name if item.file_path
            else None,
            "file_present": (Path(item.file_path).exists()
                             if item.file_path else None),
            "has_contact": bool(item.contact_person),
            "demo": is_demo_evidence(item),
            "attributes": item.attributes or {},
            "created_at": item.created_at.isoformat()
            if item.created_at else None,
        }))
    items = [entry for _, entry in sorted(keyed, key=lambda pair: pair[0])]
    counts = {status: 0 for status in STATUS_ORDER}
    for entry in items:
        counts[entry["status"]] += 1
    return {"stand": now.astimezone(VIENNA).isoformat(),
            "soon_days": soon_days, "counts": counts, "items": items}


def expiring_summary(session, now: datetime | None = None,
                     soon_days: int | None = None) -> dict:
    """The daily chain's hook: CURRENT rows (replaced history is not a
    warning) that are expired, expire within soon_days, or are not yet
    valid. Empty lists = nothing to do; the caller logs summary_lines."""
    overview = library_overview(session, now, soon_days,
                                include_replaced=False)
    pick = {ABGELAUFEN: [], BALD: [], NOCH_NICHT: []}
    for entry in overview["items"]:
        if entry["status"] in pick:
            pick[entry["status"]].append(
                {"id": entry["id"], "kind": entry["kind"],
                 "title": entry["title"],
                 "detail": entry["status_detail"]})
    return {"stand": overview["stand"], "soon_days": overview["soon_days"],
            "abgelaufen": pick[ABGELAUFEN], "laeuft_bald_ab": pick[BALD],
            "noch_nicht_gueltig": pick[NOCH_NICHT]}


def summary_lines(summary: dict) -> list[str]:
    """German log lines; [] when the library needs no attention (a
    daily chain must stay quiet on a quiet day)."""
    lines: list[str] = []
    for key, heading in (("abgelaufen", "abgelaufen"),
                         ("laeuft_bald_ab",
                          f"läuft in ≤ {summary['soon_days']} Tagen ab"),
                         ("noch_nicht_gueltig", "noch nicht gültig")):
        lines.extend(
            f"Nachweis {heading}: [{entry['kind']}] "
            f"{entry['title']} — {entry['detail']}"
            for entry in summary[key]
        )
    return lines
