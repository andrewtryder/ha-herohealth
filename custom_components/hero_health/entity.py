"""Shared entity helpers and Home Assistant timezone-aware datetime parsing."""

from __future__ import annotations

from datetime import datetime, tzinfo
from typing import TYPE_CHECKING

from herohealth.eligibility import parse_hero_datetime as _sdk_parse_hero_datetime
from herohealth.models import is_low_medication
from homeassistant.helpers.update_coordinator import CoordinatorEntity
from homeassistant.util import dt as dt_util

if TYPE_CHECKING:
    from .coordinator import HeroCoordinator

__all__ = [
    "HeroEntity",
    "is_low_medication",
    "parse_hero_datetime",
]


def parse_hero_datetime(value: str, tz: tzinfo | None = None) -> datetime:
    """Parse offsets as supplied; attach confirmed tz or default to HA-local."""
    return _sdk_parse_hero_datetime(value, tz or dt_util.get_default_time_zone())


class HeroEntity(CoordinatorEntity):
    _attr_has_entity_name = True

    def __init__(self, coordinator: HeroCoordinator, key: str) -> None:
        super().__init__(coordinator)
        self._key = key
        owner_id = coordinator.entry.unique_id or coordinator.entry.entry_id
        self._attr_unique_id = f"{owner_id}_{key}"

    @property
    def device_info(self):
        return self.coordinator.device_info
