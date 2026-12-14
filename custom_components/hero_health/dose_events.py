"""Home Assistant wrapper over herohealth recent dose event normalization."""

from __future__ import annotations

from collections.abc import Iterable
from datetime import datetime, tzinfo
from typing import Any

from herohealth.events import (
    TAKEN_DOSE_STATUSES,
    TRACKED_DOSE_STATUSES,
    dose_event_attributes,
    dose_event_key,
    dose_event_medications,
    dose_event_status,
    iter_recent_dose_events,
    tracked_dose_events,
)
from herohealth.events import dose_event_datetime as _sdk_dose_event_datetime
from herohealth.events import latest_taken_event as _sdk_latest_taken_event
from herohealth.events import sort_dose_events as _sdk_sort_dose_events
from homeassistant.util import dt as dt_util

__all__ = [
    "TAKEN_DOSE_STATUSES",
    "TRACKED_DOSE_STATUSES",
    "dose_event_attributes",
    "dose_event_datetime",
    "dose_event_key",
    "dose_event_medications",
    "dose_event_status",
    "iter_recent_dose_events",
    "latest_taken_event",
    "sort_dose_events",
    "tracked_dose_events",
]


def dose_event_datetime(
    event: dict[str, Any], tz: tzinfo | None = None
) -> tuple[datetime | None, str | None]:
    """Return the best event timestamp using HA's local timezone fallback."""
    return _sdk_dose_event_datetime(event, tz or dt_util.get_default_time_zone())


def latest_taken_event(
    payload: Any, tz: tzinfo | None = None
) -> tuple[dict[str, Any], datetime, str] | None:
    """Return the newest taken/taken-late event using HA's local timezone fallback."""
    return _sdk_latest_taken_event(payload, tz or dt_util.get_default_time_zone())


def sort_dose_events(
    events: Iterable[dict[str, Any]], tz: tzinfo | None = None
) -> list[dict[str, Any]]:
    """Sort events oldest to newest using HA's local timezone fallback."""
    return _sdk_sort_dose_events(events, tz or dt_util.get_default_time_zone())
