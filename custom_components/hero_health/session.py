"""Per-entry Home Assistant session, cookie isolation, and Store adapter."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import tzinfo
from typing import Any

import aiohttp
from herohealth import (
    AsyncHeroClient,
    AsyncSessionStore,
    AuthError,
    DispenseJournalError,
    RateLimitError,
    TokenSet,
)
from herohealth.journal import (
    AS_NEEDED_DISPENSE_ATTEMPT_RETENTION_SECONDS,
    as_needed_block_reason,
    build_legacy_scheduled_markers,
    compute_scheduled_expiry,
    has_pending_as_needed_dispense,
    merge_as_needed_records_for_verification,
    normalize_as_needed_attempts,
    normalize_scheduled_journal,
    prune_as_needed_attempts,
    prune_scheduled_journal,
    scheduled_block_reason,
    verify_as_needed_readback,
)
from herohealth.models import AccountIdentity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.storage import Store

_STORAGE_LOCKS_KEY = f"{__name__}.storage_locks"

HeroDispenseJournalError = DispenseJournalError

__all__ = [
    "AS_NEEDED_DISPENSE_ATTEMPT_RETENTION_SECONDS",
    "HAStoreAdapter",
    "HeroDispenseJournalError",
    "HeroSession",
    "async_store_entry_tokens",
]


def _storage_key(entry_id: str) -> str:
    return f"hero_health.{entry_id}"


def _entry_storage_lock(hass: HomeAssistant, entry_id: str) -> asyncio.Lock:
    """Return the per-entry lock shared by every writer of this Store key."""
    locks: dict[str, asyncio.Lock] = hass.data.setdefault(_STORAGE_LOCKS_KEY, {})
    if entry_id not in locks:
        locks[entry_id] = asyncio.Lock()
    return locks[entry_id]


class HAStoreAdapter(AsyncSessionStore):
    """Thin :class:`AsyncSessionStore` adapter over Home Assistant's ``Store``."""

    def __init__(
        self,
        store: Store[dict[str, Any]],
        *,
        hass: HomeAssistant | None = None,
        entry_id: str | None = None,
    ) -> None:
        self._store = store
        self._hass = hass
        self._entry_id = entry_id

    async def load(self) -> dict[str, Any] | None:
        if self._hass is not None and isinstance(self._entry_id, str):
            async with _entry_storage_lock(self._hass, self._entry_id):
                return await self._store.async_load()
        return await self._store.async_load()

    async def save(self, data: dict[str, Any]) -> None:
        if self._hass is not None and isinstance(self._entry_id, str):
            async with _entry_storage_lock(self._hass, self._entry_id):
                await self._store.async_save(data)
        else:
            await self._store.async_save(data)


async def async_store_entry_tokens(
    hass: HomeAssistant,
    entry_id: str,
    tokens: TokenSet,
    email: str,
    account_id: str | None,
) -> None:
    """Replace an entry's persisted tokens with freshly validated ones.

    Used by reauth/reconfigure so the reloaded entry does not retry a stale
    refresh token. Dispense idempotency state is preserved only when the
    identity is unchanged, mirroring ``HeroSession.async_initialize``.
    """
    store = Store[dict[str, Any]](hass, 1, _storage_key(entry_id), atomic_writes=True)
    identity = AccountIdentity(email=email, account_id=account_id or "").to_dict()
    async with _entry_storage_lock(hass, entry_id):
        saved = await store.async_load()
        state: dict[str, Any] = (
            dict(saved)
            if isinstance(saved, dict) and saved.get("identity") == identity
            else {"identity": identity}
        )
        state["tokens"] = tokens.to_dict()
        await store.async_save(state)


class HeroSession:
    """Home Assistant per-entry adapter around :class:`herohealth.AsyncHeroClient`."""

    def __init__(
        self,
        hass: HomeAssistant,
        entry_id: str,
        email: str,
        password: str,
        account_id: str | None,
        *,
        persist: bool = True,
        device_tz: tzinfo | None = None,
    ) -> None:
        self._hass = hass
        self._entry_id = entry_id
        self._email = email
        self._password = password
        self.account_id = account_id
        self._device_tz: tzinfo | None = device_tz
        self._identity = AccountIdentity(
            email=email, account_id=account_id or ""
        ).to_dict()
        self._store = Store[dict[str, Any]](
            hass, 1, _storage_key(entry_id), atomic_writes=True
        )
        self._persist = persist
        # Hero's authentication cookies must not be shared with Home Assistant.
        # auto_cleanup is False so async_close() always owns detach(); otherwise a
        # persistent entry would only close the session on Home Assistant stop and
        # leak a clientsession across reloads.
        self._http: aiohttp.ClientSession | None = async_create_clientsession(
            hass,
            cookie_jar=aiohttp.CookieJar(),
            timeout=aiohttp.ClientTimeout(total=25),
            auto_cleanup=False,
        )
        self._sdk = AsyncHeroClient(
            session=self._http,
            auth_session=self._http,
            account_id=account_id,
            persist_tokens=False,
            load_dotenv=False,
            use_env=False,
            device_tz=device_tz,
            token_refresh_margin=0.0,
        )
        self._auth = self._sdk.oauth
        self._tokens: TokenSet | None = None
        self._last_dispense_id: str | None = None
        self._dispense_attempt: dict[str, str] | None = None
        self._dispense_journal: dict[str, dict[str, Any]] = {}
        self._as_needed_dispense_attempts: dict[str, dict[str, Any]] = {}
        self.client: AsyncHeroClient | None = self._sdk
        self._lock = asyncio.Lock()
        self._state_lock = asyncio.Lock()
        self._as_needed_state_lock = asyncio.Lock()

    @property
    def tokens(self) -> TokenSet | None:
        """Return the current token set (used to hand validated tokens to an entry)."""
        return self._tokens

    @property
    def device_tz(self) -> tzinfo | None:
        return getattr(self, "_device_tz", None)

    @device_tz.setter
    def device_tz(self, value: tzinfo | None) -> None:
        self._device_tz = value
        sdk = getattr(self, "_sdk", None)
        if sdk is not None:
            sdk.device_tz = value
        if value is not None:
            journal = self._get_journal()
            for sched_str, entry in journal.items():
                if isinstance(entry, dict) and "expires_at" not in entry:
                    exp = compute_scheduled_expiry(sched_str, device_tz=value)
                    if exp is not None:
                        entry["expires_at"] = exp

    async def async_initialize(self) -> AsyncHeroClient:
        self._tokens = None
        saved = (await self._store.async_load() or {}) if self._persist else {}
        saved_identity = saved.get("identity") if isinstance(saved, dict) else None
        identity_matches = saved_identity == self._current_identity()
        if identity_matches and isinstance(saved, dict):
            token_data = saved.get("tokens")
            if isinstance(token_data, dict):
                try:
                    self._tokens = TokenSet.from_dict(token_data)
                except KeyError, TypeError, ValueError:
                    pass
        if identity_matches and isinstance(saved, dict):
            self._dispense_journal = normalize_scheduled_journal(
                saved.get("dispense_journal"),
                device_tz=self.device_tz,
                legacy_last_dispense_id=saved.get("last_dispense_id"),
                legacy_dispense_attempt=saved.get("dispense_attempt"),
            )
            self._as_needed_dispense_attempts = normalize_as_needed_attempts(
                saved.get("as_needed_dispense_attempts")
            )
        else:
            self._dispense_journal = {}
            self._as_needed_dispense_attempts = {}

        self._prune_dispense_journal()
        self._prune_as_needed_dispense_attempts()
        self._sync_legacy_fields()
        await self._async_ensure_tokens()
        assert self._tokens
        if getattr(self, "_sdk", None) is not None:
            self._sdk.tokens = self._tokens
            self._sdk._store_loaded = True
            self.client = self._sdk
        return getattr(self, "client", None)  # type: ignore[return-value]

    def _get_journal(self) -> dict[str, dict[str, Any]]:
        if not hasattr(self, "_dispense_journal") or self._dispense_journal is None:
            self._dispense_journal = {}
        return self._dispense_journal

    def _get_as_needed_attempts(self) -> dict[str, dict[str, Any]]:
        if (
            not hasattr(self, "_as_needed_dispense_attempts")
            or self._as_needed_dispense_attempts is None
        ):
            self._as_needed_dispense_attempts = {}
        return self._as_needed_dispense_attempts

    def _prune_as_needed_dispense_attempts(self) -> None:
        prune_as_needed_attempts(self._get_as_needed_attempts())

    @property
    def dispense_journal(self) -> dict[str, dict[str, Any]]:
        """Return a copy of the current in-memory dispense journal."""
        self._prune_dispense_journal()
        return dict(self._get_journal())

    def _sync_legacy_fields(self) -> None:
        self._last_dispense_id, self._dispense_attempt = build_legacy_scheduled_markers(
            self._get_journal()
        )

    def _prune_dispense_journal(self) -> None:
        prune_scheduled_journal(self._get_journal(), device_tz=self.device_tz)

    def _build_state_snapshot(self) -> dict[str, Any]:
        state: dict[str, Any] = {}
        if getattr(self, "_tokens", None):
            state["tokens"] = self._tokens.to_dict()
        if getattr(self, "_identity", None):
            state["identity"] = self._identity
        self._prune_dispense_journal()
        self._prune_as_needed_dispense_attempts()
        self._sync_legacy_fields()
        if self._dispense_journal:
            state["dispense_journal"] = self._dispense_journal
        as_needed_attempts = normalize_as_needed_attempts(
            self._get_as_needed_attempts()
        )
        if as_needed_attempts:
            state["as_needed_dispense_attempts"] = as_needed_attempts
        if self._last_dispense_id:
            state["last_dispense_id"] = self._last_dispense_id
        if self._dispense_attempt:
            state["dispense_attempt"] = self._dispense_attempt
        return state

    async def _async_save_state(self) -> None:
        if not self._persist:
            return
        if not hasattr(self, "_state_lock"):
            self._state_lock = asyncio.Lock()
        async with self._state_lock:
            state = self._build_state_snapshot()
            hass = getattr(self, "_hass", None)
            entry_id = getattr(self, "_entry_id", None)
            if hass is not None and isinstance(entry_id, str):
                async with _entry_storage_lock(hass, entry_id):
                    await self._store.async_save(state)
            else:
                await self._store.async_save(state)

    async def _async_save_as_needed_state_and_verify(
        self, expected_records: dict[str, dict[str, Any]]
    ) -> None:
        store = self._store
        is_ha_store = isinstance(store, Store)
        hass = getattr(self, "_hass", None)
        if not hasattr(self, "_state_lock"):
            self._state_lock = asyncio.Lock()

        async with self._state_lock:
            entry_id = getattr(self, "_entry_id", None)
            if hass is not None and isinstance(entry_id, str):
                async with _entry_storage_lock(hass, entry_id):
                    await self._async_merge_prn_records_and_verify(
                        expected_records, is_ha_store, hass
                    )
            else:
                await self._async_merge_prn_records_and_verify(
                    expected_records, is_ha_store, hass
                )

    async def _async_merge_prn_records_and_verify(
        self,
        expected_records: dict[str, dict[str, Any]],
        is_ha_store: bool,
        hass: HomeAssistant | None,
    ) -> None:
        if is_ha_store and getattr(hass, "is_stopping", False):
            raise DispenseJournalError(
                "Cannot verify PRN storage while Home Assistant is stopping"
            )

        saved = await self._store.async_load()
        identity = self._current_identity()
        state = merge_as_needed_records_for_verification(
            saved,
            expected_records,
            identity,
            self._build_state_snapshot(),
        )
        await self._store.async_save(state)
        if is_ha_store and getattr(hass, "is_stopping", False):
            raise DispenseJournalError(
                "PRN storage write was deferred during Home Assistant shutdown"
            )

        verified = await self._store.async_load()
        if is_ha_store and getattr(hass, "is_stopping", False):
            raise DispenseJournalError(
                "Cannot verify PRN storage while Home Assistant is stopping"
            )
        self._as_needed_dispense_attempts = verify_as_needed_readback(
            verified, expected_records, identity
        )

    def _current_identity(self) -> dict[str, str]:
        return getattr(
            self,
            "_identity",
            AccountIdentity(
                email=getattr(self, "_email", ""),
                account_id=getattr(self, "account_id", None) or "",
            ).to_dict(),
        )

    async def _async_ensure_tokens(
        self, *, force_refresh: bool = False, force_login: bool = False
    ) -> None:
        async with self._lock:
            if (
                not force_refresh
                and not force_login
                and self._tokens
                and not self._tokens.is_expired(leeway=300.0)
            ):
                return
            try:
                if not force_login and self._tokens and self._tokens.refresh_token:
                    tokens = await self._auth.refresh_access_token(
                        self._tokens.refresh_token
                    )
                    if not tokens.refresh_token:
                        tokens.refresh_token = self._tokens.refresh_token
                else:
                    tokens = await self._auth.login_with_password(
                        self._email, self._password
                    )
            except RateLimitError:
                raise
            except AuthError:
                if not force_login and self._email and self._password:
                    self._tokens = None
                    try:
                        tokens = await self._auth.login_with_password(
                            self._email, self._password
                        )
                    except RateLimitError:
                        raise
                    except AuthError:
                        await self._async_save_state()
                        raise
                else:
                    raise
            self._tokens = tokens
            sdk = getattr(self, "_sdk", None)
            if sdk is not None:
                sdk.tokens = tokens
            await self._async_save_state()

    async def async_execute(
        self, operation: Callable[[AsyncHeroClient], Awaitable[Any]]
    ) -> Any:
        await self._async_ensure_tokens()
        assert self.client
        try:
            return await operation(self.client)
        except RateLimitError:
            raise
        except AuthError:
            await self._async_ensure_tokens(force_refresh=True)
            assert self.client
            return await operation(self.client)

    async def async_save_dispense_id(
        self,
        identifier: str,
        *,
        device_tz: tzinfo | None = None,
        expires_at: float | None = None,
    ) -> None:
        if not self._persist:
            return
        journal = self._get_journal()
        previous = journal.get(identifier)
        entry: dict[str, Any] = {
            "status": "completed",
            "recorded_at": time.time(),
        }
        exp = expires_at or compute_scheduled_expiry(
            identifier, device_tz=device_tz or self.device_tz
        )
        if exp is not None:
            entry["expires_at"] = exp
        journal[identifier] = entry
        try:
            await self._async_save_state()
        except BaseException as err:
            if isinstance(previous, dict) and previous.get("status") in {
                "start_sent",
                "outcome_unknown",
            }:
                journal[identifier] = previous
            else:
                fallback: dict[str, Any] = {
                    "status": "outcome_unknown",
                    "recorded_at": (
                        previous.get("recorded_at", time.time())
                        if isinstance(previous, dict)
                        else time.time()
                    ),
                }
                if exp is not None:
                    fallback["expires_at"] = exp
                journal[identifier] = fallback
            if isinstance(err, asyncio.CancelledError):
                raise
            raise DispenseJournalError(
                "Could not persist scheduled dispense completion"
            ) from err

    async def async_last_dispense_id(self) -> str | None:
        if not self._persist:
            return None
        self._sync_legacy_fields()
        return self._last_dispense_id

    async def async_mark_dispense_start_sent(
        self,
        scheduled_datetime: str,
        *,
        device_tz: tzinfo | None = None,
        expires_at: float | None = None,
    ) -> None:
        """Persist ambiguity before waiting for the device completion event."""
        if not self._persist:
            raise DispenseJournalError(
                "Persistent storage is required before a scheduled dispense can start"
            )
        journal = self._get_journal()
        previous = journal.get(scheduled_datetime)
        entry: dict[str, Any] = {
            "status": "outcome_unknown",
            "recorded_at": time.time(),
        }
        exp = expires_at or compute_scheduled_expiry(
            scheduled_datetime, device_tz=device_tz or self.device_tz
        )
        if exp is not None:
            entry["expires_at"] = exp
        journal[scheduled_datetime] = entry
        try:
            await self._async_save_state()
        except asyncio.CancelledError:
            if previous is None:
                journal.pop(scheduled_datetime, None)
            else:
                journal[scheduled_datetime] = previous
            raise
        except Exception as err:
            if previous is None:
                journal.pop(scheduled_datetime, None)
            else:
                journal[scheduled_datetime] = previous
            raise DispenseJournalError(
                "Could not persist scheduled dispense start state"
            ) from err

    async def async_dispense_outcome_unknown(self, scheduled_datetime: str) -> bool:
        if not self._persist:
            return False
        entry = self._get_journal().get(scheduled_datetime)
        return bool(
            isinstance(entry, dict)
            and entry.get("status") in {"start_sent", "outcome_unknown"}
        )

    def is_dispense_blocked(self, scheduled_datetime: str) -> tuple[bool, str | None]:
        """Check whether a dose is blocked by recent completed or unknown state."""
        reason = scheduled_block_reason(
            self._get_journal(), scheduled_datetime, device_tz=self.device_tz
        )
        return (reason is not None, reason)

    @property
    def as_needed_dispense_pending(self) -> bool:
        """Return whether any PRN request still has an unknown outcome."""
        return has_pending_as_needed_dispense(self._get_as_needed_attempts())

    def as_needed_dispense_block_reason(self, request_id: str) -> str | None:
        """Return the reason a PRN request ID cannot be opened again."""
        return as_needed_block_reason(self._get_as_needed_attempts(), request_id)

    def _get_as_needed_state_lock(self) -> asyncio.Lock:
        if not hasattr(self, "_as_needed_state_lock"):
            self._as_needed_state_lock = asyncio.Lock()
        return self._as_needed_state_lock

    async def async_mark_as_needed_dispense_start_sent(self, request_id: str) -> None:
        """Persist a PRN request as outcome-unknown before sending it to Hero."""
        if not getattr(self, "_persist", False):
            raise DispenseJournalError(
                "Persistent storage is required before a PRN dispense can start"
            )
        if not isinstance(request_id, str) or not request_id:
            raise DispenseJournalError("A PRN request ID is required")

        async with self._get_as_needed_state_lock():
            self._prune_as_needed_dispense_attempts()
            attempts = self._get_as_needed_attempts()
            if reason := as_needed_block_reason(attempts, request_id):
                raise DispenseJournalError(f"PRN dispense request is blocked: {reason}")

            attempts[request_id] = {
                "status": "outcome_unknown",
                "recorded_at": time.time(),
            }
            try:
                await self._async_save_as_needed_state_and_verify(
                    {request_id: dict(attempts[request_id])}
                )
            except asyncio.CancelledError:
                attempts.pop(request_id, None)
                raise
            except Exception as err:
                attempts.pop(request_id, None)
                raise DispenseJournalError(
                    "Could not persist the PRN dispense attempt"
                ) from err

    async def async_complete_as_needed_dispense(self, request_id: str) -> None:
        """Persist that a PRN request was handled and clear its pending status."""
        if not getattr(self, "_persist", False):
            raise DispenseJournalError(
                "Persistent storage is required to complete a PRN dispense"
            )
        if not isinstance(request_id, str) or not request_id:
            raise DispenseJournalError("A PRN request ID is required")

        async with self._get_as_needed_state_lock():
            attempts = self._get_as_needed_attempts()
            existing = attempts.get(request_id)
            existing_status = (
                existing.get("status") if isinstance(existing, dict) else None
            )
            if isinstance(existing_status, str) and existing_status in {
                "completed",
                "acknowledged",
            }:
                return
            previous_unknown = bool(
                isinstance(existing, dict)
                and existing.get("status") == "outcome_unknown"
            )
            attempts[request_id] = {
                "status": "completed",
                "recorded_at": time.time(),
            }
            try:
                await self._async_save_as_needed_state_and_verify(
                    {request_id: dict(attempts[request_id])}
                )
            except BaseException as err:
                attempts[request_id] = {
                    "status": "outcome_unknown",
                    "recorded_at": (
                        existing.get("recorded_at", time.time())
                        if previous_unknown and isinstance(existing, dict)
                        else time.time()
                    ),
                }
                if isinstance(err, asyncio.CancelledError):
                    raise
                raise DispenseJournalError(
                    "Could not persist PRN dispense completion"
                ) from err

    async def async_acknowledge_as_needed_dispense(self) -> bool:
        """Acknowledge all unresolved PRN outcomes after manual reconciliation."""
        if not getattr(self, "_persist", False):
            return False
        async with self._get_as_needed_state_lock():
            attempts = self._get_as_needed_attempts()
            unknowns = {
                request_id: dict(record)
                for request_id, record in attempts.items()
                if record.get("status") == "outcome_unknown"
            }
            if not unknowns:
                return False
            recorded_at = time.time()
            for request_id in unknowns:
                attempts[request_id] = {
                    "status": "acknowledged",
                    "recorded_at": recorded_at,
                }
            try:
                await self._async_save_as_needed_state_and_verify(
                    {request_id: dict(attempts[request_id]) for request_id in unknowns}
                )
            except asyncio.CancelledError:
                attempts.update(unknowns)
                raise
            except Exception as err:
                attempts.update(unknowns)
                raise DispenseJournalError(
                    "Could not persist PRN dispense acknowledgement"
                ) from err
            return True

    async def async_close(self) -> None:
        """Detach the per-entry HTTP session (including on config-entry reload)."""
        if self._http is not None:
            self._http.detach()
            self._http = None
        return None
