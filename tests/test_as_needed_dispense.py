"""Integration tests for the administrator as-needed dispense actions."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest
import voluptuous as vol
from homeassistant.auth.const import GROUP_ID_ADMIN, GROUP_ID_USER
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import Context
from homeassistant.exceptions import (
    HomeAssistantError,
    ServiceValidationError,
    Unauthorized,
)
from homeassistant.util import dt as dt_util
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hero_health import async_setup
from custom_components.hero_health.api.exceptions import (
    HeroAsNeededDispenseDenied,
    HeroAuthenticationError,
    HeroConnectionError,
    HeroDispenseError,
    HeroDispenseOutcomeUnknown,
)
from custom_components.hero_health.binary_sensor import DispenseAvailableSensor
from custom_components.hero_health.const import (
    DOMAIN,
    SERVICE_ACKNOWLEDGE_AS_NEEDED_DISPENSE,
    SERVICE_DISPENSE,
    SERVICE_DISPENSE_AS_NEEDED,
)
from custom_components.hero_health.session import HeroSession


@pytest.fixture
async def as_needed(hass):
    """Use the real service registry and journal, with mocked Hero calls."""
    entry = MockConfigEntry(domain=DOMAIN, unique_id="fake")
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.LOADED)
    session = HeroSession(hass, entry.entry_id, "test@example.invalid", "fake", "fake")
    session._store.async_save = AsyncMock(wraps=session._store.async_save)
    client = SimpleNamespace(dispense_as_needed=AsyncMock())

    async def execute(operation):
        return await operation(client)

    session.async_execute = AsyncMock(side_effect=execute)
    scheduled = dt_util.now().isoformat()
    coordinator = SimpleNamespace(
        entry=entry,
        session=session,
        dispense_lock=asyncio.Lock(),
        async_refresh=AsyncMock(),
        async_request_refresh=AsyncMock(),
        last_update_success=True,
        data={
            "medications": [{"slot": 1, "hero_pill_id": 123}],
            "doses": {
                "dates": [
                    {
                        "times": [
                            {
                                "scheduled_datetime": scheduled,
                                "doses": [{"state": "time_to_take"}],
                            }
                        ]
                    }
                ]
            },
        },
    )
    entry.runtime_data = SimpleNamespace(session=session, coordinator=coordinator)
    assert await async_setup(hass, {})
    admin = await hass.auth.async_create_user("Admin", group_ids=[GROUP_ID_ADMIN])
    context = Context(user_id=admin.id)

    async def call(service=SERVICE_DISPENSE_AS_NEEDED, *, context=context, **overrides):
        data = {"config_entry_id": entry.entry_id}
        if service == SERVICE_DISPENSE_AS_NEEDED:
            data.update({"hero_pill_id": "123", "quantity": 1, "confirm": True})
        if service == SERVICE_ACKNOWLEDGE_AS_NEEDED_DISPENSE:
            data["confirm"] = True
        data.update(overrides)
        await hass.services.async_call(
            DOMAIN, service, data, context=context, blocking=True
        )

    yield SimpleNamespace(
        call=call,
        context=context,
        client=client,
        session=session,
        coordinator=coordinator,
    )
    await session.async_close()


async def test_as_needed_refreshes_and_persists_before_start(as_needed):
    async def dispense(pill_id, quantity, *, on_start_sent):
        assert (pill_id, quantity) == (123, 1)
        as_needed.coordinator.async_refresh.assert_awaited_once()
        await on_start_sent()
        assert as_needed.session.as_needed_dispense_pending
        as_needed.session._store.async_save.assert_awaited_once()
        return {"success": True, "status": "completed"}

    as_needed.client.dispense_as_needed.side_effect = dispense
    first, second = await asyncio.gather(
        as_needed.call(), as_needed.call(), return_exceptions=True
    )
    assert first is None
    assert isinstance(second, ServiceValidationError)
    assert second.translation_key == "duplicate_as_needed_dispense"
    assert not as_needed.session.as_needed_dispense_pending
    as_needed.coordinator.async_request_refresh.assert_awaited_once()
    as_needed.client.dispense_as_needed.assert_awaited_once()


@pytest.mark.parametrize(
    "service", [SERVICE_DISPENSE_AS_NEEDED, SERVICE_ACKNOWLEDGE_AS_NEEDED_DISPENSE]
)
async def test_as_needed_actions_require_admin_and_confirmation(
    hass, as_needed, service
):
    user = await hass.auth.async_create_user("Regular", group_ids=[GROUP_ID_USER])
    with pytest.raises(Unauthorized):
        await as_needed.call(service, context=Context(user_id=user.id))
    with pytest.raises(Unauthorized):
        await as_needed.call(service, context=Context())
    with pytest.raises(ServiceValidationError) as exc:
        await as_needed.call(service, confirm=False)
    assert exc.value.translation_key == "as_needed_confirmation_required"
    as_needed.coordinator.async_refresh.assert_not_awaited()
    as_needed.session._store.async_save.assert_not_awaited()
    as_needed.client.dispense_as_needed.assert_not_awaited()


@pytest.mark.parametrize("quantity", [0, -1, True, 1.5, "1"])
async def test_as_needed_rejects_invalid_quantity(as_needed, quantity):
    with pytest.raises(vol.Invalid):
        await as_needed.call(quantity=quantity)
    as_needed.coordinator.async_refresh.assert_not_awaited()


@pytest.mark.parametrize(
    ("pill_id", "medications"),
    [
        ("321", [{"slot": 1, "hero_pill_id": 123}]),
        ("123", [{"slot": 1}]),
        ("123", [{"hero_pill_id": 123}]),
        ("123", [{"slot": 1, "hero_pill_id": 123, "stored_in_hero": False}]),
        ("123", [{"slot": 1, "hero_pill_id": 123}, {"slot": 2, "hero_pill_id": "123"}]),
        ("123", [{"slot": 1, "hero_pill_id": 123}, {"slot": 1, "hero_pill_id": 456}]),
        (True, [{"hero_pill_id": "True"}]),
        ("123", None),
    ],
)
async def test_as_needed_requires_exact_loaded_medication(
    as_needed, pill_id, medications
):
    as_needed.coordinator.data["medications"] = medications
    with pytest.raises(ServiceValidationError) as exc:
        await as_needed.call(hero_pill_id=pill_id)
    assert exc.value.translation_key == "as_needed_medication_unavailable"
    as_needed.client.dispense_as_needed.assert_not_awaited()


async def test_as_needed_refresh_failure_blocks_dispense(as_needed):
    as_needed.coordinator.last_update_success = False
    with pytest.raises(HomeAssistantError) as exc:
        await as_needed.call()
    assert exc.value.translation_key == "dose_state_unavailable"
    as_needed.client.dispense_as_needed.assert_not_awaited()


@pytest.mark.parametrize(
    ("error", "translation_key"),
    [
        (HeroConnectionError, "connection_failure"),
        (HeroAuthenticationError, "authentication_required"),
        (HeroDispenseError, "as_needed_dispense_rejected"),
    ],
)
async def test_as_needed_errors_before_start_leave_no_hold(
    as_needed, error, translation_key
):
    as_needed.client.dispense_as_needed.side_effect = error("failure")
    with pytest.raises(HomeAssistantError) as exc:
        await as_needed.call()
    assert exc.value.translation_key == translation_key
    assert not as_needed.session.as_needed_dispense_pending


async def test_as_needed_passcode_requirement_has_actionable_error(as_needed):
    as_needed.client.dispense_as_needed.side_effect = HeroAsNeededDispenseDenied(
        "as_needed_passcode_required", "Hero requires a passcode"
    )
    with pytest.raises(ServiceValidationError) as exc:
        await as_needed.call()
    assert exc.value.translation_key == "as_needed_passcode_required"
    as_needed.session._store.async_save.assert_not_awaited()


async def test_as_needed_unknown_outcome_blocks_both_dispense_actions(as_needed):
    async def interrupted(*_args, on_start_sent):
        await on_start_sent()
        raise HeroDispenseOutcomeUnknown("completion missing")

    as_needed.client.dispense_as_needed.side_effect = interrupted
    sensor = DispenseAvailableSensor(as_needed.coordinator)
    assert sensor.is_on
    with pytest.raises(HomeAssistantError) as exc:
        await as_needed.call()
    assert exc.value.translation_key == "as_needed_dispense_outcome_unknown"
    assert not sensor.is_on

    another_context = Context(user_id=as_needed.context.user_id)
    for service in (SERVICE_DISPENSE, SERVICE_DISPENSE_AS_NEEDED):
        with pytest.raises(ServiceValidationError) as exc:
            await as_needed.call(service, context=another_context)
        assert exc.value.translation_key == "as_needed_dispense_outcome_unknown"
    as_needed.client.dispense_as_needed.assert_awaited_once()

    await as_needed.call(SERVICE_ACKNOWLEDGE_AS_NEEDED_DISPENSE)
    assert sensor.is_on
    assert not as_needed.session.as_needed_dispense_pending
    with pytest.raises(ServiceValidationError) as exc:
        await as_needed.call()
    assert exc.value.translation_key == "duplicate_as_needed_dispense"


async def test_unknown_scheduled_outcome_blocks_as_needed_dispense(as_needed):
    await as_needed.session.async_mark_dispense_start_sent(dt_util.now().isoformat())
    with pytest.raises(ServiceValidationError) as exc:
        await as_needed.call()
    assert exc.value.translation_key == "dispense_outcome_unknown"
    as_needed.client.dispense_as_needed.assert_not_awaited()


@pytest.mark.parametrize("write_error", [True, False])
async def test_as_needed_journal_write_failure_blocks_start(as_needed, write_error):
    started = Mock()

    async def dispense(*_args, on_start_sent):
        await on_start_sent()
        started()

    if write_error:
        as_needed.session._store.async_save.side_effect = OSError("unable to write")
    else:
        as_needed.session._store.async_save.return_value = None
    as_needed.client.dispense_as_needed.side_effect = dispense
    with pytest.raises(HomeAssistantError) as exc:
        await as_needed.call()
    assert exc.value.translation_key == "dispense_journal_unavailable"
    started.assert_not_called()
