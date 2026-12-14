"""Shared normalized Hero state."""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, tzinfo
from typing import TYPE_CHECKING, Any

from herohealth import AsyncHeroClient, AuthError, HeroError, RateLimitError
from herohealth.models import (
    extract_device_metadata,
    extract_vacation_mode,
    is_low_medication,
    normalize_stats,
    validate_snapshot_payloads,
)
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import DEFAULT_SCAN_INTERVAL_MINUTES
from .session import HeroSession

if TYPE_CHECKING:
    from . import HeroHealthConfigEntry

_LOGGER = logging.getLogger(__name__)


class HeroCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(
        self,
        hass: HomeAssistant,
        entry: HeroHealthConfigEntry | ConfigEntry,
        session: HeroSession,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name="Hero Health",
            update_interval=timedelta(
                minutes=getattr(entry, "options", {}).get(
                    "scan_interval", DEFAULT_SCAN_INTERVAL_MINUTES
                )
            ),
        )
        self.entry, self.session, self.dispense_lock = entry, session, asyncio.Lock()
        self.device_tz: tzinfo | None = None
        self._eligibility_refresh_task: asyncio.Task[None] | None = None
        self._last_eligibility_refresh_boundary: datetime | None = None
        self._pending_eligibility_refresh_boundary: datetime | None = None

    @callback
    def async_schedule_eligibility_refresh(self, boundary: datetime) -> None:
        """Refresh once when a scheduled-dose eligibility boundary is reached."""
        if (
            boundary == self._last_eligibility_refresh_boundary
            or boundary == self._pending_eligibility_refresh_boundary
        ):
            _LOGGER.debug(
                "Scheduled-dose eligibility refresh already handled for this boundary"
            )
            return

        task = self._eligibility_refresh_task
        if task is not None and not task.done():
            self._pending_eligibility_refresh_boundary = boundary
            _LOGGER.debug(
                "Scheduled-dose eligibility refresh queued behind active refresh"
            )
            return

        self._last_eligibility_refresh_boundary = boundary
        self._pending_eligibility_refresh_boundary = None
        _LOGGER.debug(
            "Scheduled-dose timer fired; requesting authoritative Hero refresh"
        )
        self._eligibility_refresh_task = self.hass.async_create_task(
            self._async_execute_eligibility_refresh()
        )

    async def _async_execute_eligibility_refresh(self) -> None:
        """Execute authoritative coordinator refresh for scheduled-dose boundaries."""
        try:
            while True:
                try:
                    await self.async_refresh()
                    if self.last_update_success:
                        _LOGGER.debug(
                            "Scheduled-dose authoritative Hero refresh "
                            "completed successfully"
                        )
                    else:
                        _LOGGER.debug(
                            "Scheduled-dose authoritative Hero refresh completed "
                            "with update failure"
                        )
                except Exception:
                    _LOGGER.debug(
                        "Scheduled-dose authoritative Hero refresh failed",
                        exc_info=True,
                    )

                pending = self._pending_eligibility_refresh_boundary
                if (
                    pending is None
                    or pending == self._last_eligibility_refresh_boundary
                ):
                    self._pending_eligibility_refresh_boundary = None
                    break

                self._last_eligibility_refresh_boundary = pending
                self._pending_eligibility_refresh_boundary = None
                _LOGGER.debug(
                    "Scheduled-dose timer fired; requesting authoritative Hero refresh"
                )
        finally:
            self._eligibility_refresh_task = None

    @property
    def device_info(self) -> DeviceInfo:
        status = (self.data or {}).get("status", {})
        meta = extract_device_metadata(status)
        kwargs: dict[str, Any] = {
            "identifiers": {
                ("hero_health", self.entry.unique_id or self.entry.entry_id)
            },
            "manufacturer": "Hero Health",
            "model": meta.model,
            "name": meta.name,
        }
        if meta.serial_number is not None:
            kwargs["serial_number"] = meta.serial_number
        if meta.hw_version is not None:
            kwargs["hw_version"] = meta.hw_version

        return DeviceInfo(**kwargs)

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            results = await self.session.async_execute(self._async_fetch_snapshot)
            offline, status, config, doses, events, stats, schedules, flags = results
            for result in (offline, status, config, doses):
                if isinstance(result, Exception):
                    raise result
            validate_snapshot_payloads(offline, status, config, doses)
            pills = config["config"].get("pills", [])
            medications = [
                {
                    **pill,
                    "is_low": is_low_medication(
                        pill.get("pill_level_enum"), pill.get("pill_level_calculated")
                    ),
                }
                for pill in pills
                if isinstance(pill, dict)
            ]
            valid_schedules = (
                schedules
                if isinstance(schedules, dict) and not isinstance(schedules, Exception)
                else None
            )
            vacation_mode = extract_vacation_mode(flags)

            meta = extract_device_metadata(status)
            if meta.device_timezone:
                try:
                    self.device_tz = await dt_util.async_get_time_zone(
                        meta.device_timezone
                    )
                except Exception:
                    self.device_tz = None

            if hasattr(self.session, "device_tz"):
                self.session.device_tz = self.device_tz

            clean_stats = normalize_stats(stats, (self.data or {}).get("stats"))

            return {
                "offline": offline,
                "status": status,
                "vacation_mode": vacation_mode,
                "medications": medications,
                "doses": doses,
                "schedules": valid_schedules,
                "events": (
                    events
                    if isinstance(events, dict)
                    else (self.data or {}).get("events", {})
                ),
                "stats": clean_stats,
            }
        except RateLimitError as err:
            retry_after = err.retry_after
            if retry_after is None or not 0 < retry_after <= 86400:
                retry_after = 300
            raise UpdateFailed(
                "Hero temporarily rate limited requests", retry_after=retry_after
            ) from err
        except AuthError as err:
            raise ConfigEntryAuthFailed("Hero authentication required") from err
        except HeroError as err:
            raise UpdateFailed(str(err)) from err
        except Exception as err:
            raise UpdateFailed("Hero returned an unexpected snapshot") from err

    async def _async_fetch_snapshot(self, client: AsyncHeroClient | Any) -> list[Any]:
        """Fetch one coordinator snapshot under a single auth lifecycle."""
        today = dt_util.now().date().isoformat()
        results = await asyncio.gather(
            client.device.check_offline(),
            client.user.status(),
            client.device.last_d2d_config(),
            client.home.doses(),
            client.home.events(),
            client.insights.stats(date=today),
            client.meds.pills_by_schedules(),
            client.user.flags(),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException) and not isinstance(result, Exception):
                raise result
        # The flags endpoint is optional. A failure there only affects vacation mode.
        for result in results[:-1]:
            if isinstance(result, RateLimitError):
                continue
            if isinstance(result, AuthError):
                raise result
        return results
