"""End-to-end config-flow behavior using Home Assistant's flow manager."""

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
import voluptuous as vol
from herohealth import (
    AuthError,
    HeroConnectionError,
    HeroError,
    RateLimitError,
    TokenSet,
)
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.const import CONF_EMAIL, CONF_PASSWORD
from homeassistant.helpers.selector import TextSelector
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.hero_health.const import CONF_ACCOUNT_ID, DOMAIN


def test_config_translation_descriptions_exist():
    """Each configuration form has translated help text."""
    import json
    from pathlib import Path

    translations = json.loads(
        (
            Path(__file__).parents[1]
            / "custom_components/hero_health/translations/en.json"
        ).read_text()
    )
    for step in ("user", "reconfigure", "account", "reauth_confirm"):
        content = translations["config"]["step"][step]
        assert content["description"]
        assert content["data_description"]


class FakeClient:
    def __init__(self, accounts, status_data=None):
        self.accounts = accounts
        status_return = status_data if status_data is not None else {}
        self.user = SimpleNamespace(
            status=AsyncMock(return_value=status_return),
            flags=AsyncMock(return_value={"in_vacation_mode": False}),
        )
        self.device = SimpleNamespace(
            check_offline=AsyncMock(return_value={"hero_offline": False}),
            last_d2d_config=AsyncMock(return_value={"config": {"pills": []}}),
        )
        self.home = SimpleNamespace(
            doses=AsyncMock(return_value={"dates": []}),
            events=AsyncMock(return_value={}),
        )
        self.insights = SimpleNamespace(stats=AsyncMock(return_value={}))
        self.meds = SimpleNamespace(
            pills_by_schedules=AsyncMock(return_value={"schedules": []})
        )
        self.caregivers = SimpleNamespace(
            patient_list=AsyncMock(return_value=self.accounts)
        )


class FakeSession:
    accounts = [{"account_id": "fake-account-1", "device_nickname": "Demo Hero"}]
    status_data = None
    initialize_error = None
    initialize_errors = []
    closed = 0

    def __init__(self, *_args, **_kwargs):
        self.client = FakeClient(self.accounts, self.status_data)
        self.tokens = TokenSet(
            "fresh-access", "fresh-refresh", expires_in=3600, created_at=9999999999
        )

    async def async_initialize(self):
        if self.initialize_errors:
            error = self.initialize_errors.pop(0)
            if error is not None:
                raise error
        if self.initialize_error:
            raise self.initialize_error
        return self.client

    async def async_execute(self, operation):
        return await operation(self.client)

    async def async_close(self):
        type(self).closed += 1


@pytest.fixture
def fake_sessions(monkeypatch):
    FakeSession.accounts = [
        {"account_id": "fake-account-1", "device_nickname": "Demo Hero"}
    ]
    FakeSession.status_data = None
    FakeSession.initialize_error = None
    FakeSession.initialize_errors = []
    FakeSession.closed = 0
    monkeypatch.setattr(
        "custom_components.hero_health.config_flow.HeroSession", FakeSession
    )
    monkeypatch.setattr("custom_components.hero_health.HeroSession", FakeSession)
    return FakeSession


@pytest.fixture(autouse=True)
async def _unload_loaded_hero_entries(hass):
    """Cancel coordinator refresh timers created by reauth/reconfigure reloads."""
    yield
    await hass.async_block_till_done()
    for entry in hass.config_entries.async_entries(DOMAIN):
        if getattr(entry, "runtime_data", None) is not None:
            assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_user_flow_creates_single_account_entry(hass, fake_sessions):
    form = await hass.config_entries.flow.async_init(DOMAIN, context={"source": "user"})
    password_selector = next(
        value
        for key, value in form["data_schema"].schema.items()
        if isinstance(key, vol.Marker) and key.schema == CONF_PASSWORD
    )
    assert isinstance(password_selector, TextSelector)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
        data={CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "fake-password"},
    )
    assert result["type"] == "create_entry"
    assert result["title"] == "Hero Health"
    assert result["data"][CONF_ACCOUNT_ID] == "fake-account-1"
    assert result["data"][CONF_PASSWORD] == "fake-password"
    assert fake_sessions.closed == 2


@pytest.mark.asyncio
async def test_user_flow_selects_multiple_accounts(hass, fake_sessions):
    fake_sessions.accounts = [
        {"account_id": "fake-account-1", "device_nickname": "Demo Hero One"},
        {"account_id": "fake-account-2", "device_nickname": "Demo Hero Two"},
    ]
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
        data={CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "fake-password"},
    )
    assert result["type"] == "form"
    assert result["step_id"] == "account"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ACCOUNT_ID: "fake-account-2"}
    )
    assert result["type"] == "create_entry"
    assert result["data"][CONF_ACCOUNT_ID] == "fake-account-2"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (AuthError("no"), "invalid_auth"),
        (RateLimitError("limited", retry_after=60), "cannot_connect"),
        (HeroConnectionError("no"), "cannot_connect"),
        (HeroError("generic"), "invalid_response"),
    ],
)
async def test_user_flow_reports_sanitized_errors(hass, fake_sessions, error, expected):
    fake_sessions.initialize_error = error
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
        data={CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "fake-password"},
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": expected}
    assert "fake-password" not in str(result)


@pytest.mark.asyncio
async def test_flow_handles_empty_accounts_and_validation_errors(hass, fake_sessions):
    fake_sessions.accounts = []
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
        data={CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "fake-password"},
    )
    assert result["errors"] == {"base": "invalid_response"}
    fake_sessions.accounts = [{"account_id": "fake-account-1"}]
    fake_sessions.initialize_errors = [None, HeroConnectionError("offline")]
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
        data={CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "fake-password"},
    )
    assert result["errors"] == {"base": "cannot_connect"}

    # Validation RateLimitError -> cannot_connect (never invalid_auth)
    fake_sessions.initialize_errors = [None, RateLimitError("limited", retry_after=30)]
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
        data={CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "fake-password"},
    )
    assert result["errors"] == {"base": "cannot_connect"}

    # Validation HeroAuthenticationError
    fake_sessions.initialize_errors = [None, AuthError("auth")]
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
        data={CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "fake-password"},
    )
    assert result["errors"] == {"base": "invalid_auth"}

    # Validation HeroError
    fake_sessions.initialize_errors = [None, HeroError("generic error")]
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
        data={CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "fake-password"},
    )
    assert result["errors"] == {"base": "invalid_response"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "accounts_payload",
    [
        [],
        {"results": []},
    ],
)
async def test_empty_caregiver_list_falls_back_to_primary_user_status_account(
    hass, fake_sessions, accounts_payload
):
    """Primary dispenser accounts discover account_id via user_status fallback."""
    fake_sessions.accounts = accounts_payload
    fake_sessions.status_data = {"account_id": "primary-account-123"}
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
        data={CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "fake-password"},
    )
    assert result["type"] == "create_entry"
    assert result["data"][CONF_ACCOUNT_ID] == "primary-account-123"
    assert result["result"].unique_id == "primary-account-123"


@pytest.mark.asyncio
async def test_empty_caregiver_list_supports_integer_account_id(hass, fake_sessions):
    """Integer account_id in user_status is accepted and converted to string."""
    fake_sessions.accounts = []
    fake_sessions.status_data = {"account_id": 98765}
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
        data={CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "fake-password"},
    )
    assert result["type"] == "create_entry"
    assert result["data"][CONF_ACCOUNT_ID] == "98765"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad_status",
    [
        {},
        {"account_id": None},
        {"account_id": ""},
        {"account_id": "   "},
        {"account_id": False},
        {"account_id": True},
        {"account_id": 0},
        {"account_id": -5},
        {"account_id": ["nested"]},
        {"account_id": {"nested": "dict"}},
        "not-a-dict",
    ],
)
async def test_empty_caregiver_list_rejects_invalid_primary_account_id(
    hass, fake_sessions, bad_status
):
    """Invalid or missing account_id fails closed with invalid_response."""
    fake_sessions.accounts = []
    fake_sessions.status_data = bad_status
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
        data={CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "fake-password"},
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": "invalid_response"}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "malformed_accounts",
    [
        "not-a-list",
        123,
        None,
        {"results": "not-a-list"},
        {"not_results": []},
    ],
)
async def test_malformed_caregiver_response_does_not_invoke_fallback(
    hass, fake_sessions, malformed_accounts
):
    """Malformed caregiver responses fail closed without querying fallback."""
    fake_sessions.accounts = malformed_accounts
    fake_sessions.status_data = {"account_id": "should-not-be-used"}
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
        data={CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "fake-password"},
    )
    assert result["type"] == "form"
    assert result["errors"] == {"base": "invalid_response"}


@pytest.mark.asyncio
async def test_account_step_without_input_shows_form(hass, fake_sessions):
    fake_sessions.accounts = [
        {"account_id": "fake-account-1", "device_nickname": "Demo Hero One"},
        {"account_id": "fake-account-2", "device_nickname": "Demo Hero Two"},
    ]
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": "user"},
        data={CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "fake-password"},
    )
    assert result["type"] == "form"
    assert result["step_id"] == "account"
    # Call async_configure with None
    step_result = await hass.config_entries.flow.async_configure(
        result["flow_id"], user_input=None
    )
    assert step_result["type"] == "form"
    assert step_result["step_id"] == "account"


def _stored(key, data):
    return {"version": 1, "minor_version": 1, "key": key, "data": data}


@pytest.mark.asyncio
async def test_reauth_updates_existing_entry(hass, fake_sessions, hass_storage):
    """Regression: reauth must replace the stale persisted refresh token.

    Previously reauth only updated entry.data; the reloaded entry reloaded the
    rejected refresh token from storage and failed setup forever.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="fake-account-1",
        data={
            CONF_EMAIL: "test@example.invalid",
            CONF_PASSWORD: "old-password",
            CONF_ACCOUNT_ID: "fake-account-1",
        },
    )
    entry.add_to_hass(hass)
    key = f"hero_health.{entry.entry_id}"
    journal = {"2026-01-01T08:00:00+00:00": {"status": "completed"}}
    hass_storage[key] = _stored(
        key,
        {
            "identity": {
                "email": "test@example.invalid",
                "account_id": "fake-account-1",
            },
            "tokens": TokenSet(
                "stale", "stale-refresh", expires_in=3600, created_at=1
            ).to_dict(),
            "dispense_journal": journal,
        },
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_REAUTH, "entry_id": entry.entry_id},
    )
    assert result["type"] == "form"
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["email"] == "test@example.invalid"
    assert [str(k) for k in result["data_schema"].schema] == [CONF_PASSWORD]
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "fake-password"}
    )
    assert result["type"] == "abort"
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_PASSWORD] == "fake-password"
    assert entry.data[CONF_EMAIL] == "test@example.invalid"
    assert entry.unique_id == "fake-account-1"
    saved = hass_storage[key]["data"]
    assert saved["tokens"]["refresh_token"] == "fresh-refresh"
    # Dispense idempotency state survives a same-identity reauth.
    assert saved["dispense_journal"] == journal


@pytest.mark.asyncio
async def test_reauth_confirm_shows_invalid_auth_on_same_step(hass, fake_sessions):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="fake-account-1",
        data={
            CONF_EMAIL: "test@example.invalid",
            CONF_PASSWORD: "old-password",
            CONF_ACCOUNT_ID: "fake-account-1",
        },
    )
    entry.add_to_hass(hass)
    fake_sessions.initialize_error = AuthError("bad")
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_REAUTH, "entry_id": entry.entry_id},
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_PASSWORD: "wrong-password"}
    )
    assert result["type"] == "form"
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "invalid_auth"}
    assert entry.data[CONF_PASSWORD] == "old-password"


@pytest.mark.asyncio
async def test_reconfigure_hands_off_tokens_and_drops_foreign_journal(
    hass, fake_sessions, hass_storage
):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="fake-account-1",
        data={
            CONF_EMAIL: "old@example.invalid",
            CONF_PASSWORD: "old",
            CONF_ACCOUNT_ID: "fake-account-1",
        },
    )
    entry.add_to_hass(hass)
    key = f"hero_health.{entry.entry_id}"
    hass_storage[key] = _stored(
        key,
        {
            "identity": {"email": "old@example.invalid", "account_id": "x"},
            "tokens": TokenSet(
                "stale", "stale-refresh", expires_in=3600, created_at=1
            ).to_dict(),
            "dispense_journal": {"2026-01-01T08:00:00+00:00": {"status": "x"}},
        },
    )
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_EMAIL: "new@example.invalid", CONF_PASSWORD: "fake-password"},
    )
    assert result["reason"] == "reconfigure_successful"
    saved = hass_storage[key]["data"]
    assert saved["tokens"]["refresh_token"] == "fresh-refresh"
    assert saved["identity"] == {
        "email": "new@example.invalid",
        "account_id": "fake-account-1",
    }
    assert "dispense_journal" not in saved


@pytest.mark.asyncio
async def test_reauth_legacy_entry_without_account_uses_full_flow(hass, fake_sessions):
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_EMAIL: "old@example.invalid", CONF_PASSWORD: "old-password"},
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_REAUTH, "entry_id": entry.entry_id},
    )
    assert result["type"] == "form"
    assert result["step_id"] == "user"


@pytest.mark.asyncio
async def test_reconfigure_shows_and_updates_existing_entry(hass, fake_sessions):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="fake-account-1",
        data={
            CONF_EMAIL: "old@example.invalid",
            CONF_PASSWORD: "old",
            CONF_ACCOUNT_ID: "fake-account-1",
        },
    )
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    assert result["type"] == "form"
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "new"}
    )
    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_PASSWORD] == "new"
    assert entry.unique_id == "fake-account-1"


@pytest.mark.asyncio
async def test_reconfigure_selects_new_account(hass, fake_sessions):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="fake-account-1",
        data={
            CONF_EMAIL: "old@example.invalid",
            CONF_PASSWORD: "old",
            CONF_ACCOUNT_ID: "fake-account-1",
        },
    )
    entry.add_to_hass(hass)
    fake_sessions.accounts = [
        {"account_id": "fake-account-1", "device_nickname": "Demo Hero One"},
        {"account_id": "fake-account-2", "device_nickname": "Demo Hero Two"},
    ]
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    assert result["step_id"] == "reconfigure"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "new"}
    )
    assert result["type"] == "form"
    assert result["step_id"] == "account"
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ACCOUNT_ID: "fake-account-2"}
    )
    assert result["type"] == "abort"
    assert result["reason"] == "reconfigure_successful"
    assert entry.data[CONF_ACCOUNT_ID] == "fake-account-2"
    assert entry.unique_id == "fake-account-2"
    await hass.async_block_till_done()
    assert await hass.config_entries.async_unload(entry.entry_id)


@pytest.mark.asyncio
async def test_reconfigure_aborts_if_new_account_already_configured(
    hass, fake_sessions
):
    entry1 = MockConfigEntry(
        domain=DOMAIN,
        unique_id="fake-account-1",
        data={CONF_EMAIL: "one@example.invalid", CONF_ACCOUNT_ID: "fake-account-1"},
    )
    entry1.add_to_hass(hass)
    entry2 = MockConfigEntry(
        domain=DOMAIN,
        unique_id="fake-account-2",
        data={CONF_EMAIL: "two@example.invalid", CONF_ACCOUNT_ID: "fake-account-2"},
    )
    entry2.add_to_hass(hass)
    fake_sessions.accounts = [
        {"account_id": "fake-account-1", "device_nickname": "Demo Hero One"},
        {"account_id": "fake-account-2", "device_nickname": "Demo Hero Two"},
    ]
    # Try to reconfigure entry1 to use fake-account-2
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry1.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_EMAIL: "one@example.invalid", CONF_PASSWORD: "new"}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_ACCOUNT_ID: "fake-account-2"}
    )
    assert result["type"] == "abort"
    assert result["reason"] == "already_configured"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("error", "expected"),
    [
        (AuthError("no"), "invalid_auth"),
        (RateLimitError("limited"), "cannot_connect"),
        (HeroConnectionError("no"), "cannot_connect"),
    ],
)
async def test_reconfigure_reports_sanitized_errors(
    hass, fake_sessions, error, expected
):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="fake-account-1",
        data={CONF_EMAIL: "one@example.invalid", CONF_ACCOUNT_ID: "fake-account-1"},
    )
    entry.add_to_hass(hass)
    fake_sessions.initialize_error = error
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "fake-password"},
    )
    assert result["type"] == "form"
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": expected}


@pytest.mark.asyncio
async def test_reconfigure_handles_empty_accounts_and_validation_errors(
    hass, fake_sessions
):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="fake-account-1",
        data={CONF_EMAIL: "one@example.invalid", CONF_ACCOUNT_ID: "fake-account-1"},
    )
    entry.add_to_hass(hass)
    fake_sessions.accounts = []
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "fake-password"},
    )
    assert result["type"] == "form"
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "invalid_response"}

    fake_sessions.accounts = [{"account_id": "fake-account-1"}]
    fake_sessions.initialize_errors = [None, HeroConnectionError("offline")]
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "reconfigure", "entry_id": entry.entry_id}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"],
        {CONF_EMAIL: "test@example.invalid", CONF_PASSWORD: "fake-password"},
    )
    assert result["type"] == "form"
    assert result["step_id"] == "reconfigure"
    assert result["errors"] == {"base": "cannot_connect"}
