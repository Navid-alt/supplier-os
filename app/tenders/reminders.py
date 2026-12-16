"""Deadline reminders for procedures in the bid arc (ratified T6-D4:
deadlines become operational after decided_bid; reminder EVENTS, never
outbound mail — a human reads them on the desk).

Due reminders, computed in Vienna calendar days:
  frist_t7 / frist_t3 / frist_t1   the deadline approaches. Only the
                                   tightest DUE threshold fires: a bid
                                   decided at T-2 gets 'T-3' once, never
                                   a late 'T-7' after it
  spaetester_start                 the working-backwards schedule's
                                   latest start day has come
                                   (package.submission_schedule — the
                                   same arithmetic the package prints)
  frist_abgelaufen                 EVERY deadline passed (the last lot's
                                   too) and the procedure is still before
                                   'submitted'
  los_frist_abgelaufen             the earliest lot's deadline passed
                                   while a later lot is still open — the
                                   bid is live: T-n and the latest start
                                   now count towards the last lot
  frist_unbekannt                  no deadline known — clarify manually

Idempotent per (procedure, kind, deadline): the chain may run any number
of times a day and a Fristerstreckung (new deadline) legitimately
re-arms every reminder for the new date. Deterministic given `now`.
Multi-lot: the procedure stores its earliest and its last lot only
(deadline / deadline_latest) — reminders run against the earliest while
it is open, then against the last; the texts name that lots in between
are not tracked.
"""

import json
import logging
from datetime import date, datetime, timezone

from sqlalchemy import select

from app.models import TenderEvent, TenderProcedure
from app.tenders.deadlines import KIND_LABEL, VIENNA, last_door, local_label, next_door
from app.tenders.procedure import P, record_event

ACTOR = "worker:tender_reminders"
BID_ARC = (P.DECIDED_BID.value, P.PACKAGE_DRAFT.value, P.PACKAGE_READY.value)
THRESHOLDS = (1, 3, 7)            # tightest first

STATUS_LABEL = {"decided_bid": "Bieten entschieden",
                "package_draft": "Paket im Bau",
                "package_ready": "Paket freigegeben"}


def _stamp(deadline: datetime | None) -> str | None:
    """The idempotency key's deadline part, normalized to UTC: the same
    instant read from a parser (+02:00) and from the database (+00:00)
    must be ONE key, or every reload re-emits the reminder."""
    return (deadline.astimezone(timezone.utc).isoformat()
            if deadline is not None else None)


def _manifest(procedure) -> dict:
    """The assembled package's manifest (todos feed the schedule's lead
    days); none yet = the schedule's own defaults."""
    from app.tenders.package import PACKAGE_ROOT
    path = PACKAGE_ROOT / str(procedure.id) / "00_MANIFEST.json"
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def due_reminders(procedure, profile: dict, now: datetime,
                  manifest: dict | None = None) -> list[dict]:
    """Pure: which reminders are due for this procedure at `now`."""
    if procedure.status not in BID_ARC:
        return []
    frist = KIND_LABEL.get(procedure.deadline_kind, "Frist")
    status = STATUS_LABEL.get(procedure.status, procedure.status)
    deadline = procedure.deadline
    if deadline is None:
        note = procedure.deadline_anomaly
        return [{"kind": "frist_unbekannt", "deadline": None,
                 "text": ("Keine belastbare Frist bekannt"
                          + (f" ({note})" if note else "")
                          + " — Frist aus den Vergabeunterlagen manuell "
                            "klären")}]
    last = last_door(procedure)
    multi = last != deadline
    door = next_door(procedure, now)
    if door is None:
        # every door closed — the last lot's is the one that counts (the
        # earliest lot closing said nothing about a later one still open)
        which = f"{frist} des letzten Loses" if multi else frist
        return [{"kind": "frist_abgelaufen", "deadline": _stamp(last),
                 "text": f"{which} am {local_label(last)} (Wien) "
                         f"abgelaufen — Verfahren steht noch auf "
                         f"'{status}': Abgabe nachtragen oder Verfahren "
                         f"schließen"}]
    due: list[dict] = []
    if door != deadline:
        # the earliest lot closed, the last one is open: a live bid, not
        # one to close — and its reminders run towards the open lot
        due.append({"kind": "los_frist_abgelaufen",
                    "deadline": _stamp(deadline),
                    "text": f"{frist} des frühesten Loses am "
                            f"{local_label(deadline)} (Wien) abgelaufen — "
                            f"weitere Lose offen bis spätestens "
                            f"{local_label(door)} (Wien); Fristen "
                            f"einzelner Lose dazwischen in den Unterlagen "
                            f"prüfen · Status: {status}"})
        frist = f"{frist} des letzten Loses"
    elif multi:
        frist = f"{frist} des frühesten Loses"
    deadline = door
    stamp = _stamp(deadline)
    when = local_label(deadline)
    days = (deadline.astimezone(VIENNA).date()
            - now.astimezone(VIENNA).date()).days
    tightest = next((t for t in THRESHOLDS if days <= t), None)
    if tightest is not None:
        left = ("heute" if days == 0 else "morgen" if days == 1
                else f"in {days} Tagen")
        due.append({"kind": f"frist_t{tightest}", "deadline": stamp,
                    "text": f"T-{tightest}: {frist} {left} — {when} (Wien)"
                            f" · Status: {status}"})
    from app.tenders.package import submission_schedule
    schedule = submission_schedule(
        procedure, manifest if manifest is not None else {}, profile, now)
    start = schedule.get("spaetester_start")
    if start and now.astimezone(VIENNA).date() >= date.fromisoformat(start):
        due.append({"kind": "spaetester_start", "deadline": stamp,
                    "text": f"Spätester Bearbeitungsstart erreicht "
                            f"({start}; {schedule.get('rechnung')})"
                            f" — {frist} {when} (Wien)"})
    return due


def _already(session, procedure_id) -> set[tuple]:
    rows = session.execute(select(TenderEvent.detail).where(
        TenderEvent.procedure_id == procedure_id,
        TenderEvent.event == "reminder")).scalars()
    return {((d or {}).get("kind"), (d or {}).get("deadline")) for d in rows}


def emit_reminders(session, profile: dict | None = None,
                   now: datetime | None = None,
                   procedure_ids: list | None = None) -> dict:
    """The chain's reminder stage: one event per due, not-yet-emitted
    reminder; per-procedure savepoint. Caller commits. NO mail — the
    desk surfaces these (T6-D4)."""
    from sqlalchemy import true

    from app.tenders.profile import load_profile, profile_for
    now = now or datetime.now(timezone.utc)
    profile = profile if profile is not None else load_profile()
    stats = {"procedures": 0, "emitted": 0, "failed": 0}
    procedures = session.execute(select(TenderProcedure).where(
        TenderProcedure.status.in_(BID_ARC),
        TenderProcedure.id.in_(procedure_ids) if procedure_ids is not None
        else true(),
    ).order_by(TenderProcedure.created_at, TenderProcedure.id)
    ).scalars().all()
    for procedure in procedures:
        try:
            with session.begin_nested():
                seen = _already(session, procedure.id)
                for reminder in due_reminders(
                        procedure, profile_for(session, procedure, profile),
                        now, _manifest(procedure)):
                    key = (reminder["kind"], reminder["deadline"])
                    if key in seen:
                        continue
                    record_event(session, procedure, ACTOR, "reminder",
                                 {**reminder,
                                  "due": now.astimezone(VIENNA).date()
                                  .isoformat()})
                    seen.add(key)
                    stats["emitted"] += 1
            stats["procedures"] += 1
        except Exception as exc:
            stats["failed"] += 1
            logging.getLogger(__name__).warning(
                "reminders: %s failed: %s", procedure.procedure_key, exc
            )
    return stats


def active_reminders(session, procedures) -> dict:
    """procedure id -> its reminders for the CURRENT deadlines (the
    earliest and the last lot), newest first (what the desk shows).
    Reminders for a replaced deadline, or on a procedure that has left
    the bid arc, are history — they stay in the event trail but are no
    longer shown as open."""
    wanted = {p.id: p for p in procedures if p.status in BID_ARC}
    out: dict = {pid: [] for pid in wanted}
    if not wanted:
        return out
    rows = session.execute(select(TenderEvent).where(
        TenderEvent.procedure_id.in_(list(wanted)),
        TenderEvent.event == "reminder",
    ).order_by(TenderEvent.created_at.desc(), TenderEvent.id)).scalars()
    for event in rows:
        procedure = wanted[event.procedure_id]
        current = {_stamp(procedure.deadline), _stamp(last_door(procedure))}
        detail = event.detail or {}
        if detail.get("deadline") not in current:
            continue
        out[event.procedure_id].append({
            "kind": detail.get("kind"), "text": detail.get("text"),
            "due": detail.get("due"),
            "created_at": event.created_at.isoformat()
            if event.created_at else None})
    return out
