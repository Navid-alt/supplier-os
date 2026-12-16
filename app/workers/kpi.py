"""Monthly KPI chain: on the 1st of each month (06:00 Europe/Vienna) write
the PREVIOUS month's snapshot + archived PDF one-pager, then re-arm for
the next 1st. The weekly cumulative chain (workers/followup.py) stays as
it is; this one adds proper calendar-month periods.

Chain discipline like every self-arming job: re-arm in a finally (one
failing month must not end the cadence — the error still reaches the
failed registry), guarded by chain_already_armed (RQ retries re-run the
whole function; without the guard every retry would arm another chain).
Snapshots are idempotent per month, so a retry writes nothing twice."""

from datetime import datetime, timezone

from app.db import session_scope
from app.kpi import VIENNA, previous_month_key

RUN_HOUR = 6        # local time on the 1st: after midnight's stragglers


def next_monthly_run(now: datetime | None = None) -> datetime:
    """The next 1st-of-month RUN_HOUR in Vienna, as aware UTC."""
    local = (now or datetime.now(timezone.utc)).astimezone(VIENNA)
    candidate = local.replace(day=1, hour=RUN_HOUR, minute=0, second=0,
                              microsecond=0)
    if candidate <= local:
        year, month = ((local.year + 1, 1) if local.month == 12
                       else (local.year, local.month + 1))
        candidate = datetime(year, month, 1, RUN_HOUR, tzinfo=VIENNA)
    return candidate.astimezone(timezone.utc)


def arm_kpi_monthly_chain(now: datetime | None = None):
    """The chain's starter (for scripts/start_chains.py): schedules the
    next run unless one is already scheduled. Returns the job or None."""
    from app.workers.queue import rearm_if_not_already_armed
    return rearm_if_not_already_armed(
        "followup", kpi_monthly_job, next_monthly_run(now))


def kpi_monthly_job(month: str | None = None):
    """Snapshot + PDF for `month` (default: the month that just ended)."""
    try:
        with session_scope() as session:
            from app.kpi_report import take_monthly_snapshot
            key = month or previous_month_key()
            snapshot, created = take_monthly_snapshot(session, key)
            session.commit()
            return (f"kpi month {key}: snapshot {snapshot.id} "
                    + ("written" if created else "already present"))
    finally:
        arm_kpi_monthly_chain()
