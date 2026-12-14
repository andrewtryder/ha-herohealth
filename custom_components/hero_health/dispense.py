"""Home Assistant dispense eligibility wrappers delegating to the herohealth SDK."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime, tzinfo
from typing import Any

from herohealth.eligibility import (
    DispenseEligibility,
    find_loaded_pill,
    has_unknown_scheduled_dispense,
    hero_pill_id_text,
    is_as_needed_enabled,
)
from herohealth.eligibility import (
    evaluate_dispense_eligibility as _sdk_evaluate_dispense_eligibility,
)
from homeassistant.util import dt as dt_util

__all__ = [
    "DispenseEligibility",
    "evaluate_dispense_eligibility",
    "find_loaded_pill",
    "has_unknown_scheduled_dispense",
    "hero_pill_id_text",
    "is_as_needed_enabled",
]


def evaluate_dispense_eligibility(
    home: dict[str, Any] | None,
    now: datetime,
    requested: str | None = None,
    journal: Mapping[str, Any] | None = None,
    device_tz: tzinfo | None = None,
    *,
    as_needed_dispense_pending: bool = False,
) -> DispenseEligibility:
    """Evaluate scheduled-dose eligibility using HA's local timezone fallback."""
    return _sdk_evaluate_dispense_eligibility(
        home,
        now,
        requested=requested,
        journal=journal,
        device_tz=device_tz or dt_util.get_default_time_zone(),
        as_needed_dispense_pending=as_needed_dispense_pending,
    )
