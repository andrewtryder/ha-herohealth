"""Hero Health integration setup and native service actions."""

from __future__ import annotations

import voluptuous as vol
from herohealth import (
    AsNeededDispenseDenied,
    AuthError,
    DispenseError,
    DispenseJournalError,
    DispenseOutcomeUnknown,
    HeroConnectionError,
    HeroError,
    RateLimitError,
)
from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.const import ATTR_CONFIG_ENTRY_ID as HA_ATTR_CONFIG_ENTRY_ID
from homeassistant.core import Context, HomeAssistant, ServiceCall
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    ConfigEntryNotReady,
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_admin_service
from homeassistant.util import dt as dt_util

from .const import (
    ATTR_CONFIRM,
    ATTR_HERO_PILL_ID,
    ATTR_QUANTITY,
    ATTR_SCHEDULED_DATETIME,
    DOMAIN,
    PLATFORMS,
    SERVICE_ACKNOWLEDGE_AS_NEEDED_DISPENSE,
    SERVICE_DISPENSE,
    SERVICE_DISPENSE_AS_NEEDED,
    SERVICE_REFRESH,
    HeroHealthRuntimeData,
)
from .coordinator import HeroCoordinator
from .dispense import (
    evaluate_dispense_eligibility,
    find_loaded_pill,
    has_unknown_scheduled_dispense,
    is_as_needed_enabled,
)
from .session import HeroSession

type HeroHealthConfigEntry = ConfigEntry[HeroHealthRuntimeData]
CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)
_AS_NEEDED_OUTCOME_UNKNOWN = "as_needed_dispense_outcome_unknown"
_AS_NEEDED_OUTCOME_MESSAGE = (
    "Hero did not confirm the as-needed dispense outcome. Check the dispenser "
    "and acknowledge the outcome before dispensing again."
)


class HeroAdminRequired(Unauthorized):
    """Raised when remote dispensing is attempted without administrator privileges."""

    def __init__(
        self,
        message: str = (
            "Administrator privileges are required to dispense medication remotely"
        ),
        *,
        context: Context | None = None,
    ) -> None:
        super().__init__(context=context)
        self.args = (message,)
        self.translation_domain = DOMAIN
        self.translation_key = "admin_required"


async def _async_enforce_admin_authorization(
    hass: HomeAssistant, context: Context | None
) -> None:
    if context is None or not getattr(context, "user_id", None):
        raise HeroAdminRequired(
            "An authenticated administrator context is required to dispense "
            "medication remotely",
            context=context,
        )
    if not hasattr(hass, "auth") or hass.auth is None:
        raise HeroAdminRequired(
            "Authentication manager is not available",
            context=context,
        )
    user = await hass.auth.async_get_user(context.user_id)
    if user is None or not user.is_admin:
        raise HeroAdminRequired(
            "Administrator privileges are required to dispense medication remotely",
            context=context,
        )


async def async_setup(hass: HomeAssistant, _config: dict) -> bool:
    """Register integration actions once, independently of loaded entries."""

    async def handle_refresh(call: ServiceCall) -> None:
        await _async_refresh(hass, call)

    async def handle_dispense(call: ServiceCall) -> None:
        await _async_dispense(hass, call)

    async def handle_as_needed_dispense(call: ServiceCall) -> None:
        await _async_dispense_as_needed(hass, call)

    async def handle_acknowledge_as_needed_dispense(call: ServiceCall) -> None:
        await _async_acknowledge_as_needed_dispense(hass, call)

    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_REFRESH,
        handle_refresh,
        schema=vol.Schema({vol.Required(HA_ATTR_CONFIG_ENTRY_ID): cv.string}),
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_DISPENSE,
        handle_dispense,
        schema=vol.Schema(
            {
                vol.Required(HA_ATTR_CONFIG_ENTRY_ID): cv.string,
                vol.Optional(ATTR_SCHEDULED_DATETIME): cv.string,
            }
        ),
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_DISPENSE_AS_NEEDED,
        handle_as_needed_dispense,
        schema=vol.Schema(
            {
                vol.Required(HA_ATTR_CONFIG_ENTRY_ID): cv.string,
                vol.Required(ATTR_HERO_PILL_ID): vol.Any(str, int),
                vol.Required(ATTR_QUANTITY): _validate_quantity,
                vol.Required(ATTR_CONFIRM): bool,
            }
        ),
    )
    async_register_admin_service(
        hass,
        DOMAIN,
        SERVICE_ACKNOWLEDGE_AS_NEEDED_DISPENSE,
        handle_acknowledge_as_needed_dispense,
        schema=vol.Schema(
            {
                vol.Required(HA_ATTR_CONFIG_ENTRY_ID): cv.string,
                vol.Required(ATTR_CONFIRM): bool,
            }
        ),
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: HeroHealthConfigEntry) -> bool:
    session = HeroSession(
        hass,
        entry.entry_id,
        entry.data["email"],
        entry.data["password"],
        entry.data.get("account_id"),
    )
    try:
        await session.async_initialize()
        coordinator = HeroCoordinator(hass, entry, session)
        await coordinator.async_config_entry_first_refresh()
        if coordinator.device_tz is not None:
            session.device_tz = coordinator.device_tz
    except RateLimitError as err:
        await session.async_close()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="setup_connection_failure"
        ) from err
    except AuthError as err:
        await session.async_close()
        raise ConfigEntryAuthFailed(
            translation_domain=DOMAIN, translation_key="authentication_required"
        ) from err
    except HeroConnectionError as err:
        await session.async_close()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="setup_connection_failure"
        ) from err
    except HeroError as err:
        await session.async_close()
        raise ConfigEntryNotReady(
            translation_domain=DOMAIN, translation_key="unexpected_response"
        ) from err
    except Exception:
        await session.async_close()
        raise
    entry.runtime_data = HeroHealthRuntimeData(session=session, coordinator=coordinator)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def _async_refresh(hass: HomeAssistant, call: ServiceCall) -> None:
    await _coordinator_for_call(hass, call).async_request_refresh()


async def _async_dispense(hass: HomeAssistant, call: ServiceCall) -> None:
    entry_id = call.data.get(HA_ATTR_CONFIG_ENTRY_ID)
    scheduled = call.data.get(ATTR_SCHEDULED_DATETIME)
    await async_dispense_dose(
        hass, entry_id, scheduled, context=getattr(call, "context", None)
    )


def _validate_quantity(value: object) -> int:
    if type(value) is not int or value < 1:
        raise vol.Invalid("Quantity must be a positive whole number")
    return value


def _require_confirmation(confirm: bool) -> None:
    if confirm is not True:
        raise ServiceValidationError(
            "Explicit confirmation is required for this action",
            translation_domain=DOMAIN,
            translation_key="as_needed_confirmation_required",
        )


async def _async_refresh_for_dispense(coordinator: HeroCoordinator) -> None:
    await coordinator.async_refresh()
    if not coordinator.last_update_success:
        raise HomeAssistantError(
            "Unable to confirm current Hero dose state; dispensing was not attempted",
            translation_domain=DOMAIN,
            translation_key="dose_state_unavailable",
        )


async def _async_refresh_after_dispense(coordinator: HeroCoordinator) -> None:
    try:
        await coordinator.async_request_refresh()
    except Exception:
        pass


def _dispense_journal_unavailable() -> HomeAssistantError:
    return HomeAssistantError(
        "Home Assistant could not save the dispense record. Check the dispenser "
        "before trying again.",
        translation_domain=DOMAIN,
        translation_key="dispense_journal_unavailable",
    )


async def _async_dispense_as_needed(hass: HomeAssistant, call: ServiceCall) -> None:
    await async_dispense_as_needed(
        hass,
        call.data[HA_ATTR_CONFIG_ENTRY_ID],
        call.data[ATTR_HERO_PILL_ID],
        call.data[ATTR_QUANTITY],
        context=call.context,
        confirm=call.data[ATTR_CONFIRM],
    )


async def async_dispense_as_needed(
    hass: HomeAssistant,
    entry_id: str | None,
    requested_pill_id: str | int,
    quantity: int,
    *,
    context: Context | None,
    confirm: bool,
    button_selection: tuple[str | None, int] | None = None,
) -> None:
    """Apply the same dispense safeguards to service calls and button presses."""
    await _async_enforce_admin_authorization(hass, context)
    _require_confirmation(confirm)
    assert context is not None
    request_id = context.id
    coordinator = _coordinator_for_entry_id(hass, entry_id)
    if button_selection is not None and coordinator.dispense_lock.locked():
        raise ServiceValidationError(
            "A Hero dispense action is already in progress",
            translation_domain=DOMAIN,
            translation_key="dispense_in_progress",
        )
    async with coordinator.dispense_lock:
        session = coordinator.session
        if reason := session.as_needed_dispense_block_reason(request_id):
            raise ServiceValidationError(
                _AS_NEEDED_OUTCOME_MESSAGE
                if reason == _AS_NEEDED_OUTCOME_UNKNOWN
                else "This as-needed dispense request has already been handled",
                translation_domain=DOMAIN,
                translation_key=reason,
            )
        await _async_refresh_for_dispense(coordinator)
        if has_unknown_scheduled_dispense(session.dispense_journal):
            raise ServiceValidationError(
                "The outcome of a scheduled dispense is unknown",
                translation_domain=DOMAIN,
                translation_key="dispense_outcome_unknown",
            )
        pill = find_loaded_pill(coordinator.data.get("medications"), requested_pill_id)
        if pill is None or (
            button_selection is not None
            and (
                not is_as_needed_enabled(pill)
                or (pill.get("name"), pill["slot"]) != button_selection
            )
        ):
            raise ServiceValidationError(
                "The requested medication is unavailable for as-needed dispensing",
                translation_domain=DOMAIN,
                translation_key="as_needed_medication_unavailable",
            )
        try:
            await session.async_execute(
                lambda client: client.dispense_as_needed_ws(
                    pill[ATTR_HERO_PILL_ID],
                    quantity,
                    dry_run=False,
                    confirm=True,
                    on_start_sent=lambda: (
                        session.async_mark_as_needed_dispense_start_sent(request_id)
                    ),
                )
            )
            await session.async_complete_as_needed_dispense(request_id)
        except DispenseOutcomeUnknown as err:
            await _async_refresh_after_dispense(coordinator)
            raise HomeAssistantError(
                _AS_NEEDED_OUTCOME_MESSAGE,
                translation_domain=DOMAIN,
                translation_key=_AS_NEEDED_OUTCOME_UNKNOWN,
            ) from err
        except AsNeededDispenseDenied as err:
            raise ServiceValidationError(
                str(err), translation_domain=DOMAIN, translation_key=err.reason
            ) from err
        except DispenseJournalError as err:
            await _async_refresh_after_dispense(coordinator)
            raise _dispense_journal_unavailable() from err
        except DispenseError as err:
            raise ServiceValidationError(
                "Hero could not approve the as-needed dispense",
                translation_domain=DOMAIN,
                translation_key="as_needed_dispense_rejected",
            ) from err
        except HeroConnectionError as err:
            raise HomeAssistantError(
                "Unable to connect to Hero during the action",
                translation_domain=DOMAIN,
                translation_key="connection_failure",
            ) from err
        except RateLimitError as err:
            raise HomeAssistantError(
                "Hero temporarily rate limited requests",
                translation_domain=DOMAIN,
                translation_key="connection_failure",
            ) from err
        except AuthError as err:
            raise HomeAssistantError(
                "Hero authentication is required",
                translation_domain=DOMAIN,
                translation_key="authentication_required",
            ) from err
        await _async_refresh_after_dispense(coordinator)


async def _async_acknowledge_as_needed_dispense(
    hass: HomeAssistant, call: ServiceCall
) -> None:
    await _async_enforce_admin_authorization(hass, call.context)
    _require_confirmation(call.data[ATTR_CONFIRM])
    coordinator = _coordinator_for_call(hass, call)
    async with coordinator.dispense_lock:
        try:
            acknowledged = (
                await coordinator.session.async_acknowledge_as_needed_dispense()
            )
        except DispenseJournalError as err:
            raise _dispense_journal_unavailable() from err
        if acknowledged:
            await _async_refresh_after_dispense(coordinator)


async def async_dispense_dose(
    hass: HomeAssistant,
    entry_id: str | None,
    scheduled_datetime: str | None = None,
    context: Context | None = None,
) -> None:
    await _async_enforce_admin_authorization(hass, context)
    coordinator = _coordinator_for_entry_id(hass, entry_id)
    async with coordinator.dispense_lock:
        await _async_refresh_for_dispense(coordinator)
        session = getattr(coordinator, "session", None)
        device_tz = getattr(coordinator, "device_tz", None)
        if session and device_tz and session.device_tz is None:
            session.device_tz = device_tz
        journal = getattr(session, "dispense_journal", None) if session else None
        evaluation = evaluate_dispense_eligibility(
            coordinator.data.get("doses"),
            dt_util.now(),
            scheduled_datetime,
            journal=journal,
            device_tz=device_tz,
            as_needed_dispense_pending=(
                getattr(session, "as_needed_dispense_pending", False) is True
            ),
        )
        if not evaluation.eligible or not evaluation.scheduled_datetime:
            if evaluation.reason == _AS_NEEDED_OUTCOME_UNKNOWN:
                raise ServiceValidationError(
                    _AS_NEEDED_OUTCOME_MESSAGE,
                    translation_domain=DOMAIN,
                    translation_key=_AS_NEEDED_OUTCOME_UNKNOWN,
                )
            if evaluation.reason in (
                "duplicate_recent_dose",
                "dispense_outcome_unknown",
            ):
                raise ServiceValidationError(
                    (
                        "The result of this scheduled dose is unknown; confirm the "
                        "dispenser state before trying again"
                        if evaluation.reason == "dispense_outcome_unknown"
                        else "This scheduled dose was already dispensed recently"
                    ),
                    translation_domain=DOMAIN,
                    translation_key=evaluation.reason,
                )
            raise ServiceValidationError(
                "No eligible Hero scheduled dose is currently available",
                translation_domain=DOMAIN,
                translation_key="no_eligible_scheduled_dose",
                translation_placeholders={
                    "window_opens_at": (
                        evaluation.window_opens_at.isoformat()
                        if evaluation.window_opens_at
                        else ""
                    )
                },
            )
        selected = evaluation.scheduled_datetime
        try:
            await coordinator.session.async_execute(
                lambda client: client.dispense_scheduled_ws(
                    selected,
                    dry_run=False,
                    confirm=True,
                    on_start_sent=(
                        lambda: coordinator.session.async_mark_dispense_start_sent(
                            selected
                        )
                    ),
                )
            )
            await coordinator.session.async_save_dispense_id(selected)
        except DispenseOutcomeUnknown as err:
            await _async_refresh_after_dispense(coordinator)
            raise HomeAssistantError(
                "Hero may have started dispensing but did not confirm completion; "
                "do not retry this dose automatically",
                translation_domain=DOMAIN,
                translation_key="dispense_outcome_unknown",
            ) from err
        except DispenseJournalError as err:
            await _async_refresh_after_dispense(coordinator)
            raise _dispense_journal_unavailable() from err
        except HeroConnectionError as err:
            raise HomeAssistantError(
                "Unable to connect to Hero during the action",
                translation_domain=DOMAIN,
                translation_key="connection_failure",
            ) from err
        except RateLimitError as err:
            raise HomeAssistantError(
                "Hero temporarily rate limited requests",
                translation_domain=DOMAIN,
                translation_key="connection_failure",
            ) from err
        except AuthError as err:
            raise HomeAssistantError(
                "Hero authentication is required",
                translation_domain=DOMAIN,
                translation_key="authentication_required",
            ) from err
        await _async_refresh_after_dispense(coordinator)


def _coordinator_for_entry_id(
    hass: HomeAssistant, entry_id: str | None
) -> HeroCoordinator:
    if not entry_id:
        raise ServiceValidationError(
            "A Hero Health config entry is required",
            translation_domain=DOMAIN,
            translation_key="config_entry_not_found",
        )
    selected = hass.config_entries.async_get_entry(entry_id)
    if selected is None or getattr(selected, "domain", DOMAIN) != DOMAIN:
        raise ServiceValidationError(
            "The requested Hero Health config entry was not found",
            translation_domain=DOMAIN,
            translation_key="config_entry_not_found",
        )
    if (
        getattr(selected, "state", ConfigEntryState.LOADED)
        is not ConfigEntryState.LOADED
        or selected.runtime_data is None
    ):
        raise ServiceValidationError(
            "The requested Hero Health config entry is not loaded",
            translation_domain=DOMAIN,
            translation_key="config_entry_not_loaded",
        )
    return selected.runtime_data.coordinator


def _coordinator_for_call(hass: HomeAssistant, call: ServiceCall) -> HeroCoordinator:
    entry_id = call.data.get(HA_ATTR_CONFIG_ENTRY_ID)
    return _coordinator_for_entry_id(hass, entry_id)


def _find_eligible_dose(home: dict, requested: str | None) -> str:
    """Backward-compatible wrapper around the shared eligibility evaluator."""
    evaluation = evaluate_dispense_eligibility(home, dt_util.now(), requested)
    if evaluation.eligible and evaluation.scheduled_datetime:
        return evaluation.scheduled_datetime
    raise ServiceValidationError(
        "No eligible Hero scheduled dose is currently available",
        translation_domain=DOMAIN,
        translation_key="no_eligible_scheduled_dose",
    )


async def async_unload_entry(hass: HomeAssistant, entry: HeroHealthConfigEntry) -> bool:
    ok = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if not ok:
        return False
    runtime = entry.runtime_data
    async with runtime.coordinator.dispense_lock:
        await runtime.session.async_close()
        entry.runtime_data = None
    return True
