"""Shared safety checks for Hero dispensing."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime, tzinfo
from typing import Any

from .const import ATTR_HERO_PILL_ID, DISPENSE_EARLY_WINDOW, DISPENSE_LATE_WINDOW
from .entity import parse_hero_datetime


@dataclass(frozen=True, slots=True)
class DispenseEligibility:
    """The non-sensitive result of evaluating one Hero scheduled dose."""

    eligible: bool
    scheduled_datetime: str | None = None
    scheduled_at: datetime | None = None
    window_opens_at: datetime | None = None
    window_closes_at: datetime | None = None
    reason: str | None = None


def evaluate_dispense_eligibility(
    home: dict[str, Any] | None,
    now: datetime,
    requested: str | None = None,
    journal: Mapping[str, Any] | None = None,
    device_tz: tzinfo | None = None,
    *,
    as_needed_dispense_pending: bool = False,
) -> DispenseEligibility:
    """Find the earliest Hero-approved dose currently inside the safety window."""
    if as_needed_dispense_pending:
        return DispenseEligibility(False, reason="as_needed_dispense_outcome_unknown")

    candidates: list[tuple[datetime, str]] = []
    next_scheduled: tuple[datetime, str] | None = None
    journal_blocked_reason: str | None = None

    for day in (home or {}).get("dates", []):
        if not isinstance(day, dict):
            continue
        for slot in day.get("times", []):
            if not isinstance(slot, dict):
                continue
            value = slot.get("scheduled_datetime")
            if not isinstance(value, str) or (requested and value != requested):
                continue
            try:
                scheduled = parse_hero_datetime(value, device_tz)
            except TypeError, ValueError, AttributeError:
                continue
            if scheduled >= now and (
                next_scheduled is None or scheduled < next_scheduled[0]
            ):
                next_scheduled = (scheduled, value)
            if not any(
                isinstance(dose, dict) and dose.get("state") == "time_to_take"
                for dose in slot.get("doses", [])
            ):
                continue
            opens_at = scheduled - DISPENSE_EARLY_WINDOW
            closes_at = scheduled + DISPENSE_LATE_WINDOW
            if opens_at <= now <= closes_at:
                if journal and value in journal:
                    status = (
                        journal[value].get("status")
                        if isinstance(journal[value], dict)
                        else None
                    )
                    if status == "outcome_unknown":
                        journal_blocked_reason = "dispense_outcome_unknown"
                        continue
                    if status == "completed":
                        journal_blocked_reason = "duplicate_recent_dose"
                        continue
                candidates.append((scheduled, value))
    if candidates:
        scheduled, value = min(candidates)
        return DispenseEligibility(
            True,
            value,
            scheduled,
            scheduled - DISPENSE_EARLY_WINDOW,
            scheduled + DISPENSE_LATE_WINDOW,
        )
    if journal_blocked_reason:
        return DispenseEligibility(
            False,
            scheduled_at=next_scheduled[0] if next_scheduled else None,
            reason=journal_blocked_reason,
            window_opens_at=(
                (next_scheduled[0] - DISPENSE_EARLY_WINDOW) if next_scheduled else None
            ),
            window_closes_at=(
                (next_scheduled[0] + DISPENSE_LATE_WINDOW) if next_scheduled else None
            ),
        )
    if next_scheduled:
        scheduled, _ = next_scheduled
        return DispenseEligibility(
            False,
            scheduled_at=scheduled,
            window_opens_at=scheduled - DISPENSE_EARLY_WINDOW,
            window_closes_at=scheduled + DISPENSE_LATE_WINDOW,
            reason="not_eligible",
        )
    return DispenseEligibility(False, reason="not_eligible")


def hero_pill_id_text(value: Any) -> str | None:
    """Use a stable text label for a Hero medication identifier."""
    if type(value) is int and value > 0:
        return str(value)
    if isinstance(value, str) and value and value == value.strip():
        return value
    return None


def find_loaded_pill(medications: Any, requested: Any) -> dict[str, Any] | None:
    """Resolve an exact medication ID in a unique physical slot."""
    requested_id = hero_pill_id_text(requested)
    if requested_id is None or not isinstance(medications, list):
        return None
    matches = [
        pill
        for pill in medications
        if isinstance(pill, dict)
        and hero_pill_id_text(pill.get(ATTR_HERO_PILL_ID)) == requested_id
    ]
    if len(matches) != 1:
        return None
    pill = matches[0]
    slot = pill.get("slot")
    if type(slot) is not int or slot < 1 or pill.get("stored_in_hero") is False:
        return None
    if (
        sum(isinstance(med, dict) and med.get("slot") == slot for med in medications)
        != 1
    ):
        return None
    return pill


def is_as_needed_enabled(pill: dict[str, Any]) -> bool:
    """Check whether Hero's inventory reports an as-needed pill allowance."""
    max_doses = pill.get("max_doses")
    return (
        pill.get("stored_in_hero", True) is True
        and type(max_doses) is int
        and max_doses > 0
    )


def has_unknown_scheduled_dispense(journal: Mapping[str, Any]) -> bool:
    """Check whether the scheduled-dose journal has an unresolved start."""
    return any(record.get("status") == "outcome_unknown" for record in journal.values())
