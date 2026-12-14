"""Home Assistant timezone resolution and recurring schedule fallback wrapper."""

from __future__ import annotations

from datetime import datetime, tzinfo
from typing import Any

from herohealth.schedule import (
    DOW_MAP,
    TIME_RE,
)
from herohealth.schedule import (
    next_recurring_schedule as _sdk_next_recurring_schedule,
)
from homeassistant.util import dt as dt_util

__all__ = [
    "DOW_MAP",
    "TIME_RE",
    "next_recurring_schedule",
    "resolve_schedule_timezone",
]


def resolve_schedule_timezone(device_timezone: str | None) -> tzinfo:
    """Resolve the effective schedule timezone with Home Assistant local fallback."""
    if isinstance(device_timezone, str) and device_timezone.strip():
        tz = dt_util.get_time_zone(device_timezone.strip())
        if tz is not None:
            return tz
    return dt_util.get_default_time_zone()


def next_recurring_schedule(
    payload: Any,
    now: datetime,
    target_tz: tzinfo | None = None,
) -> datetime | None:
    """Compute the next recurring scheduled dose using HA default timezone fallback."""
    return _sdk_next_recurring_schedule(
        payload,
        now,
        target_tz=target_tz or dt_util.get_default_time_zone(),
    )
