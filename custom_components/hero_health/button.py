"""Hero Health button entities."""

from __future__ import annotations

import logging
from datetime import datetime
from typing import TYPE_CHECKING, Any

from homeassistant.components.button import ButtonEntity
from homeassistant.const import ATTR_FRIENDLY_NAME
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_point_in_time
from homeassistant.util import dt as dt_util

from .const import ATTR_HERO_PILL_ID, DOMAIN, SERVICE_DISPENSE
from .dispense import (
    DispenseEligibility,
    evaluate_dispense_eligibility,
    find_loaded_pill,
    has_unknown_scheduled_dispense,
    hero_pill_id_text,
    is_as_needed_enabled,
)
from .entity import HeroEntity

if TYPE_CHECKING:
    from . import HeroHealthConfigEntry
    from .coordinator import HeroCoordinator

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: HeroHealthConfigEntry,
    add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the scheduled button and discover as-needed medication buttons."""
    coordinator = entry.runtime_data.coordinator
    add_entities([DispenseScheduledDoseButton(coordinator)])
    discovered: set[str] = set()

    @callback
    def add_as_needed_buttons() -> None:
        medications = (coordinator.data or {}).get("medications")
        if not coordinator.last_update_success or not isinstance(medications, list):
            return
        buttons = []
        for pill in medications:
            if not isinstance(pill, dict) or not is_as_needed_enabled(pill):
                continue
            pill_id = hero_pill_id_text(pill.get(ATTR_HERO_PILL_ID))
            if pill_id is None or pill_id in discovered:
                continue
            if find_loaded_pill(medications, pill_id) is None:
                continue
            discovered.add(pill_id)
            buttons.append(DispenseAsNeededButton(coordinator, pill_id, pill))
        if buttons:
            add_entities(buttons)

    add_as_needed_buttons()
    entry.async_on_unload(coordinator.async_add_listener(add_as_needed_buttons))


class DispenseAsNeededButton(HeroEntity, ButtonEntity):
    """Request one pill of a specific as-needed medication."""

    _attr_translation_key = "dispense_as_needed"
    _attr_icon = "mdi:pill"
    _unrecorded_attributes = frozenset({ATTR_FRIENDLY_NAME})

    def __init__(
        self, coordinator: HeroCoordinator, pill_id: str, pill: dict[str, Any]
    ) -> None:
        super().__init__(coordinator, f"dispense_as_needed_{pill_id}")
        self._pill_id = pill_id
        self._initial_slot = pill["slot"]
        self._attr_translation_placeholders = {}
        self._update_labels(pill)

    @property
    def suggested_object_id(self) -> str:
        """Keep medication names out of automatically generated entity IDs."""
        return f"dispense_as_needed_slot_{self._initial_slot}"

    @property
    def _pill(self) -> dict[str, Any] | None:
        medications = (self.coordinator.data or {}).get("medications")
        return find_loaded_pill(medications, self._pill_id)

    @property
    def available(self) -> bool:
        if not super().available or (pill := self._pill) is None:
            return False
        session = self.coordinator.session
        return (
            is_as_needed_enabled(pill)
            and not session.as_needed_dispense_pending
            and not has_unknown_scheduled_dispense(session.dispense_journal)
        )

    def _update_labels(self, pill: dict[str, Any]) -> None:
        medication = pill.get("name")
        self._selection = (medication, pill["slot"])
        labels = {
            "medication": (
                medication
                if isinstance(medication, str) and medication
                else "medication"
            ),
            "slot": str(pill["slot"]),
        }
        if labels != self._attr_translation_placeholders:
            self._attr_translation_placeholders.update(labels)
            self.__dict__.pop("name", None)

    @callback
    def _handle_coordinator_update(self) -> None:
        if (pill := self._pill) is not None:
            self._update_labels(pill)
        super()._handle_coordinator_update()

    async def async_press(self) -> None:
        """Treat a press of the labeled one-pill button as confirmation."""
        from . import async_dispense_as_needed

        await async_dispense_as_needed(
            self.hass,
            self.coordinator.entry.entry_id,
            self._pill_id,
            1,
            context=self._context,
            confirm=True,
            button_selection=self._selection,
        )


class DispenseScheduledDoseButton(HeroEntity, ButtonEntity):
    """Dispense the currently eligible scheduled dose through the guarded action."""

    _attr_translation_key = "dispense_scheduled_dose"
    _attr_icon = "mdi:pill"
    _unrecorded_attributes = frozenset(
        {"scheduled_datetime", "window_opens_at", "window_closes_at"}
    )

    def __init__(self, coordinator: HeroCoordinator) -> None:
        super().__init__(coordinator, "dispense_scheduled_dose")
        self._timer_unsubs: list[CALLBACK_TYPE] = []
        self._scheduled_refresh_at: datetime | None = None

    @property
    def _evaluation(self) -> DispenseEligibility:
        session = getattr(self.coordinator, "session", None)
        journal = (
            getattr(session, "dispense_journal", None) if session is not None else None
        )
        device_tz = getattr(self.coordinator, "device_tz", None)
        return evaluate_dispense_eligibility(
            (self.coordinator.data or {}).get("doses"),
            dt_util.now(),
            journal=journal,
            device_tz=device_tz,
            as_needed_dispense_pending=(
                getattr(session, "as_needed_dispense_pending", False) is True
            ),
        )

    @property
    def available(self) -> bool:
        """Report integration availability independently of dispense eligibility."""
        return super().available

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        evaluation = self._evaluation
        return {
            "scheduled_datetime": (
                evaluation.scheduled_datetime if evaluation.eligible else None
            ),
            "window_opens_at": evaluation.window_opens_at,
            "window_closes_at": evaluation.window_closes_at,
        }

    @callback
    def _schedule_boundary_timers(self) -> None:
        """Schedule local timers for window boundaries without polling."""
        for unsub in self._timer_unsubs:
            unsub()
        self._timer_unsubs.clear()
        self._scheduled_refresh_at = None

        if not self.hass:
            return

        evaluation = self._evaluation
        now = dt_util.now()

        for boundary in (evaluation.window_opens_at, evaluation.window_closes_at):
            if boundary and boundary > now:
                self._timer_unsubs.append(
                    async_track_point_in_time(
                        self.hass, self._async_boundary_fired, boundary
                    )
                )
        if evaluation.scheduled_at and evaluation.scheduled_at > now:
            self._scheduled_refresh_at = evaluation.scheduled_at
            delay_seconds = (evaluation.scheduled_at - now).total_seconds()
            _LOGGER.debug(
                "Arming scheduled-dose eligibility refresh timer; "
                "delay_seconds=%.1f eligible=%s reason=%s",
                delay_seconds,
                evaluation.eligible,
                evaluation.reason,
            )
            self._timer_unsubs.append(
                async_track_point_in_time(
                    self.hass,
                    self._async_scheduled_time_fired,
                    evaluation.scheduled_at,
                )
            )

    @callback
    def _async_boundary_fired(self, _now: datetime) -> None:
        """Update HA state and rearm boundary timers."""
        self._schedule_boundary_timers()
        self.async_write_ha_state()

    @callback
    def _async_scheduled_time_fired(self, now: datetime) -> None:
        """Fetch Hero's authoritative dose state at the scheduled dose time."""
        _LOGGER.debug(
            "Scheduled-dose timer fired; requesting authoritative Hero refresh"
        )
        scheduled_at = self._scheduled_refresh_at
        if scheduled_at is not None:
            schedule_refresh = getattr(
                self.coordinator, "async_schedule_eligibility_refresh", None
            )
            if callable(schedule_refresh):
                schedule_refresh(scheduled_at)
        self._async_boundary_fired(now)

    async def async_added_to_hass(self) -> None:
        """Arm boundary timers on entity addition."""
        await super().async_added_to_hass()
        self._schedule_boundary_timers()

    async def async_will_remove_from_hass(self) -> None:
        """Clean up active timers on removal."""
        for unsub in self._timer_unsubs:
            unsub()
        self._timer_unsubs.clear()
        self._scheduled_refresh_at = None
        await super().async_will_remove_from_hass()

    @callback
    def _handle_coordinator_update(self) -> None:
        """Rearm timers whenever fresh coordinator data arrives."""
        self._schedule_boundary_timers()
        super()._handle_coordinator_update()

    async def async_press(self) -> None:
        """Delegate dispensing directly to the guarded action with context."""
        if hasattr(self.hass, "config_entries"):
            from . import async_dispense_dose

            await async_dispense_dose(
                self.hass, self.coordinator.entry.entry_id, context=self._context
            )
            return

        # Fallback for lightweight unit test harnesses where config_entries is missing
        await self.hass.services.async_call(
            DOMAIN,
            SERVICE_DISPENSE,
            {"config_entry_id": self.coordinator.entry.entry_id},
            blocking=True,
            context=self._context,
        )
