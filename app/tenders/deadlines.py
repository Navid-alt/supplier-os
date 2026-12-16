"""Deadline facts shared by the radar, the verdict engine, the API and
the reminder step: every lot deadline a notice publishes, the
plausibility guard, and deadline state relative to NOW.

Why a module of its own: the same three questions ("which doors close
when", "is that date believable", "how long from today") were answered
in several places with slightly different rules — and the stored
answers went stale. Verdict reasons now carry ABSOLUTE dates only; days
left are computed at read time (API/UI) from these helpers.

Plausibility (measured 2026-09-25 on the real store, 6,000+ notices with
both dates): TED deadlines lie 1-84 days after publication, Kerndaten
competitions 4-198 days (one 381). The outliers are not deadlines at
all: 2099-12-31 placeholders on 'unbefristet' records and the validity
end of a Sektoren-Prüfsystem (qualification system, 2020 -> 2059)
published in the deadline element. Presented as a deadline they read
'läuft noch 12,000 Tage ✓'. More than MAX_LEAD after the reference date
= NOT a deadline: flagged with a German note, treated as unknown, never
shown as a real date to act on.
"""

import json
import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

from app.time_utils import VIENNA

logger = logging.getLogger(__name__)
MAX_LEAD = timedelta(days=365)

KIND_LABEL = {"angebot": "Angebotsfrist", "teilnahme": "Teilnahmefrist"}


def local_label(moment: datetime) -> str:
    """'05.10.2026 10:00' in Vienna time — the operator-facing form."""
    return moment.astimezone(VIENNA).strftime("%d.%m.%Y %H:%M")


def anomaly(deadline: datetime | None, reference: datetime | None,
            title: str | None = None) -> str | None:
    """German note when `deadline` cannot be a real deadline, else None.
    reference = the publication date (or, lacking one, when we first saw
    the notice)."""
    if deadline is None or reference is None:
        return None
    lead = deadline - reference
    if lead <= MAX_LEAD:
        return None
    years = lead.days / 365.25
    span = (f"{years:.0f} Jahre" if years >= 2
            else f"{lead.days} Tage")
    hint = ("Laufzeitende eines Prüfsystems"
            if "prüfsystem" in (title or "").lower()
            or "pruefsystem" in (title or "").lower()
            else "Laufzeitende oder Platzhalter")
    return (f"Datum {deadline.astimezone(VIENNA).date().isoformat()} "
            f"liegt {span} nach der Veröffentlichung "
            f"({reference.astimezone(VIENNA).date().isoformat()}) — "
            f"vermutlich {hint}, NICHT als Frist gewertet")


def notice_reference(notice) -> datetime | None:
    return notice.publication_date or getattr(notice, "created_at", None)


def notice_anomaly(notice) -> str | None:
    """Read-time plausibility of a notice row's own deadline (radar list)."""
    return anomaly(notice.deadline, notice_reference(notice), notice.title)


def notice_entries(notice) -> list[tuple[datetime, str | None]]:
    """Every (deadline, kind) the notice publishes, from the richest
    archive we hold: the eForms XML (all lots, BT-131 AND BT-1311), else
    the TED search payload (all lots), else the row itself. Empty = no
    deadline information at all. Reads archives via rawstore.resolve."""
    from app import rawstore
    from app.tenders import safexml
    from app.tenders.at_eforms import eforms_deadlines
    from app.tenders.documents import eforms_archive_ref

    ref = eforms_archive_ref(notice)
    path = rawstore.resolve(ref)
    if path is not None and path.exists():
        entries: list[tuple[datetime, str | None]]
        try:
            entries = list(
                eforms_deadlines(safexml.fromstring(path.read_bytes()))
            )
        except Exception as exc:
            logger.warning("deadlines: unparseable eForms archive %s: %s", path, exc)
            entries = []
        if entries:
            return entries
    if notice.source == "ted":
        raw = rawstore.resolve(notice.raw_ref)
        if raw is not None and raw.exists():
            ted_entries: list[tuple[datetime, str | None]]
            try:
                from app.tenders.ted import deadline_entries
                ted_entries = list(deadline_entries(json.loads(
                    raw.read_text(encoding="utf-8", errors="replace"))))
            except Exception as exc:
                logger.warning("deadlines: unparseable TED archive %s: %s", raw, exc)
                ted_entries = []
            if ted_entries:
                return ted_entries
    if notice.deadline is not None:
        return [(notice.deadline, notice.deadline_kind)]
    return []


@dataclass
class DeadlineState:
    deadline: datetime | None      # earliest plausible door (act-by)
    kind: str | None
    latest: datetime | None        # latest plausible door (expiry)
    anomaly: str | None            # set = some published date is no
    #                                deadline; expiry is never inferred


def state_from_entries(entries, reference, title=None) -> DeadlineState | None:
    """Earliest/latest over the plausible entries; implausible ones are
    dropped and named. None = the notice says nothing about deadlines."""
    if not entries:
        return None
    plausible = []
    notes = []
    for moment, kind in entries:
        note = anomaly(moment, reference, title)
        if note:
            notes.append(note)
        else:
            plausible.append((moment, kind))
    if not plausible:
        return DeadlineState(None, None, None, notes[0])
    # stable min: on equal moments the FIRST entry wins (angebot before
    # teilnahme, the eforms_deadline tie rule)
    earliest = min(plausible, key=lambda e: e[0])
    latest = max(plausible, key=lambda e: e[0])
    return DeadlineState(earliest[0], earliest[1], latest[0],
                         notes[0] if notes else None)


def last_door(procedure) -> datetime | None:
    """The procedure's LAST deadline (the last lot), else its only one."""
    latest = getattr(procedure, "deadline_latest", None)
    deadline = procedure.deadline
    if latest is not None and (deadline is None or latest > deadline):
        return latest
    return deadline


def next_door(procedure, now: datetime) -> datetime | None:
    """The deadline a bid still works towards at `now`: the earliest lot
    while it is open, else the last lot while THAT is open; None when
    no deadline is known or every one has passed. Lots between the two
    are not stored on the procedure — texts that use this say so."""
    deadline = procedure.deadline
    if deadline is not None and deadline > now:
        return deadline
    last = last_door(procedure)
    if last is not None and last > now:
        return last
    return None


def all_doors_closed(procedure, now: datetime) -> bool:
    """Every published deadline has passed, PROVABLY: an anomaly (some
    published date is no deadline, the real one may still be open)
    never counts as closed."""
    last = last_door(procedure)
    return bool(last is not None and last <= now
                and not getattr(procedure, "deadline_anomaly", None))


def days_left(deadline: datetime, now: datetime | None = None) -> int:
    """Calendar days in Vienna from today to the deadline's day: 0 = the
    deadline is today, negative = passed days ago."""
    now = now or datetime.now(timezone.utc)
    return (deadline.astimezone(VIENNA).date()
            - now.astimezone(VIENNA).date()).days


def procedure_view(procedure, now: datetime | None = None) -> dict:
    """Deadline state of a procedure RELATIVE TO NOW — computed at read
    time, never stored. verdict_stale: the stored verdict was computed
    before the deadline passed, so its deadline line no longer holds."""
    now = now or datetime.now(timezone.utc)
    deadline = procedure.deadline
    view = {
        "deadline": deadline.isoformat() if deadline else None,
        "deadline_kind": procedure.deadline_kind,
        "deadline_latest": (procedure.deadline_latest.isoformat()
                            if procedure.deadline_latest else None),
        "deadline_anomaly": procedure.deadline_anomaly,
        "days_left": days_left(deadline, now) if deadline else None,
        "deadline_passed": bool(deadline is not None and deadline <= now),
        "all_deadlines_passed": all_doors_closed(procedure, now),
        "assessed_at": (procedure.assessed_at.isoformat()
                        if procedure.assessed_at else None),
    }
    assessed = procedure.assessed_at
    view["verdict_stale"] = bool(
        deadline is not None and deadline <= now
        and (assessed is None or assessed < deadline))
    return view
