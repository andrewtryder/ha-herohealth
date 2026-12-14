"""Home Assistant HeroSession persistence, reauth, and token-handoff tests."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from herohealth import AuthError, TokenSet

from custom_components.hero_health.session import HeroSession


class Http:
    def __init__(self) -> None:
        self.closed = False

    def detach(self) -> None:
        self.closed = True


@pytest.mark.asyncio
async def test_rejected_refresh_falls_back_to_password_and_persists():
    session = object.__new__(HeroSession)
    session._lock = asyncio.Lock()
    session._state_lock = asyncio.Lock()
    session._tokens = TokenSet("stale", "stale-refresh", expires_in=3600, created_at=0)
    session._email, session._password = "test@example.invalid", "fake-password"
    session._identity = {"email": "test@example.invalid", "account_id": "a"}
    session._persist = True
    session._dispense_journal = {}
    session._last_dispense_id = session._dispense_attempt = None
    session._store = SimpleNamespace(async_save=AsyncMock())
    session.client = None
    session._auth = SimpleNamespace(
        refresh_access_token=AsyncMock(side_effect=AuthError("revoked")),
        login_with_password=AsyncMock(
            return_value=TokenSet(
                "new", "new-refresh", expires_in=3600, created_at=9999999999
            )
        ),
    )
    await session._async_ensure_tokens()
    assert session.tokens.refresh_token == "new-refresh"
    saved = session._store.async_save.await_args.args[0]
    assert saved["tokens"]["refresh_token"] == "new-refresh"


@pytest.mark.asyncio
async def test_rejected_refresh_and_password_clears_stale_tokens():
    session = object.__new__(HeroSession)
    session._lock = asyncio.Lock()
    session._state_lock = asyncio.Lock()
    session._tokens = TokenSet("stale", "stale-refresh", expires_in=3600, created_at=0)
    session._email, session._password = "test@example.invalid", "fake-password"
    session._identity = {"email": "test@example.invalid", "account_id": "a"}
    session._persist = True
    session._dispense_journal = {}
    session._last_dispense_id = session._dispense_attempt = None
    session._store = SimpleNamespace(async_save=AsyncMock())
    session.client = None
    session._auth = SimpleNamespace(
        refresh_access_token=AsyncMock(side_effect=AuthError("x")),
        login_with_password=AsyncMock(side_effect=AuthError("y")),
    )
    with pytest.raises(AuthError):
        await session._async_ensure_tokens()
    saved = session._store.async_save.await_args.args[0]
    assert "tokens" not in saved
    assert session.tokens is None


@pytest.mark.asyncio
async def test_session_execute_storage_and_close_paths():
    session = object.__new__(HeroSession)
    session._lock = asyncio.Lock()
    session._tokens = TokenSet(
        "access", "refresh", expires_in=3600, created_at=9999999999
    )
    session._persist = True
    session._store = SimpleNamespace(
        async_load=AsyncMock(return_value={}), async_save=AsyncMock()
    )
    session._http = Http()
    session.client = SimpleNamespace()
    session._async_ensure_tokens = AsyncMock()
    assert await session.async_execute(AsyncMock(return_value="ok")) == "ok"
    operation = AsyncMock(side_effect=[AuthError("expired"), "retried"])
    assert await session.async_execute(operation) == "retried"
    assert session._async_ensure_tokens.await_count == 3
    await session.async_save_dispense_id("dose")
    assert session._store.async_save.await_count == 1
    assert await session.async_last_dispense_id() == "dose"
    await session.async_close()
    assert session._http is None


@pytest.mark.asyncio
async def test_persisted_tokens_are_bound_to_normalized_identity():
    tokens = TokenSet("cached", "refresh", expires_in=3600, created_at=9999999999)
    session = object.__new__(HeroSession)
    session._persist = True
    session._store = SimpleNamespace(
        async_load=AsyncMock(
            return_value={
                "tokens": tokens.to_dict(),
                "last_dispense_id": "dose",
                "dispense_attempt": {
                    "state": "outcome_unknown",
                    "scheduled_datetime": "ambiguous-dose",
                },
                "identity": {"email": "user@example.invalid", "account_id": "account"},
            }
        ),
        async_save=AsyncMock(),
    )
    session._identity = {"email": "user@example.invalid", "account_id": "account"}
    session._email, session._password, session.account_id = (
        "user@example.invalid",
        "pw",
        "account",
    )
    session._http, session._lock, session._state_lock = (
        Http(),
        asyncio.Lock(),
        asyncio.Lock(),
    )
    session._auth = SimpleNamespace(login_with_password=AsyncMock())
    session.client = None
    await session.async_initialize()
    assert session._tokens.access_token == "cached"
    session._auth.login_with_password.assert_not_awaited()
    assert await session.async_last_dispense_id() == "dose"
    assert await session.async_dispense_outcome_unknown("ambiguous-dose")


@pytest.mark.asyncio
async def test_changed_identity_discards_tokens_and_idempotency_state():
    old = TokenSet("cached", "refresh", expires_in=3600, created_at=9999999999)
    fresh = TokenSet("fresh", "refresh", expires_in=3600, created_at=9999999999)
    session = object.__new__(HeroSession)
    session._persist = True
    session._store = SimpleNamespace(
        async_load=AsyncMock(
            return_value={
                "tokens": old.to_dict(),
                "last_dispense_id": "old-dose",
                "identity": {
                    "email": "old@example.invalid",
                    "account_id": "old-account",
                },
            }
        ),
        async_save=AsyncMock(),
    )
    session._identity = {"email": "new@example.invalid", "account_id": "new-account"}
    session._email, session._password, session.account_id = (
        "new@example.invalid",
        "pw",
        "new-account",
    )
    session._http, session._lock, session._state_lock = (
        Http(),
        asyncio.Lock(),
        asyncio.Lock(),
    )
    session._auth = SimpleNamespace(login_with_password=AsyncMock(return_value=fresh))
    session.client = None
    await session.async_initialize()
    assert session._tokens.access_token == "fresh"
    assert await session.async_last_dispense_id() is None


@pytest.mark.asyncio
async def test_malformed_identity_matched_storage_falls_back_to_login():
    session = object.__new__(HeroSession)
    session._persist = True
    session._store = SimpleNamespace(
        async_load=AsyncMock(
            return_value={
                "tokens": {"access_token": None},
                "identity": {"email": "user@example.invalid", "account_id": "account"},
            }
        ),
        async_save=AsyncMock(),
    )
    session._identity = {"email": "user@example.invalid", "account_id": "account"}
    session._email, session._password, session.account_id = (
        "user@example.invalid",
        "pw",
        "account",
    )
    session._http, session._lock, session._state_lock = (
        Http(),
        asyncio.Lock(),
        asyncio.Lock(),
    )
    session._auth = SimpleNamespace(
        login_with_password=AsyncMock(
            return_value=TokenSet("fresh", "", expires_in=3600, created_at=1)
        )
    )
    session.client = None
    await session.async_initialize()
    session._auth.login_with_password.assert_awaited_once()
