"""Shared timezone and calendar-day helpers (Europe/Vienna)."""

from datetime import datetime
from typing import overload
from zoneinfo import ZoneInfo

VIENNA = ZoneInfo("Europe/Vienna")


@overload
def vienna_day_iso(moment: datetime) -> str: ...


@overload
def vienna_day_iso(moment: None) -> None: ...


def vienna_day_iso(moment: datetime | None) -> str | None:
    """Format a timezone-aware timestamp as an ISO calendar date in
    Europe/Vienna (UTC .date() would shift post-midnight local dates one
    day early)."""
    if moment is None:
        return None
    return moment.astimezone(VIENNA).date().isoformat()
