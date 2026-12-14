"""Per-entry authenticated Hero session and private HA storage."""

from __future__ import annotations

import asyncio
import time
from collections.abc import Awaitable, Callable
from datetime import datetime, tzinfo
from typing import Any

import aiohttp
from homeassistant.core import HomeAssistant
from homeassistant.helpers.aiohttp_client import async_create_clientsession
from homeassistant.helpers.storage import Store

from .api.auth import HeroAuthClient
from .api.client import HeroCloudClient
from .api.exceptions import HeroAuthenticationError
from .api.models import HeroTokens
from .const import DISPENSE_LATE_WINDOW

AS_NEEDED_DISPENSE_ATTEMPT_RETENTION_SECONDS = 48 * 60 * 60
_STORAGE_LOCKS_KEY = f"{__name__}.storage_locks"


class HeroDispenseJournalError(RuntimeError):
    """A dispense attempt could not be safely recorded in persistent storage."""


def _normalize_as_needed_attempts(value: object) -> dict[str, dict[str, Any]]:
    """Copy only valid PRN status/timestamp fields from stored data."""
    if not isinstance(value, dict):
        return {}
    normalized: dict[str, dict[str, Any]] = {}
    for request_id, record in value.items():
        if not isinstance(request_id, str) or not isinstance(record, dict):
            continue
        status = record.get("status")
        if not isinstance(status, str) or status not in {
            "outcome_unknown",
            "completed",
            "acknowledged",
        }:
            continue
        recorded_at = record.get("recorded_at")
        if not isinstance(recorded_at, (int, float)) or isinstance(recorded_at, bool):
            # Preserve malformed records conservatively for one fresh retention
            # window; unknown records remain pending regardless of this timestamp.
            recorded_at = time.time()
        normalized[request_id] = {
            "status": status,
            "recorded_at": float(recorded_at),
        }
    return normalized


def _storage_key(entry_id: str) -> str:
    return f"hero_health.{entry_id}"


def _entry_storage_lock(hass: HomeAssistant, entry_id: str) -> asyncio.Lock:
    """Return the per-entry lock shared by every writer of this Store key."""
    locks: dict[str, asyncio.Lock] = hass.data.setdefault(_STORAGE_LOCKS_KEY, {})
    if entry_id not in locks:
        locks[entry_id] = asyncio.Lock()
    return locks[entry_id]


async def async_store_entry_tokens(
    hass: HomeAssistant,
    entry_id: str,
    tokens: HeroTokens,
    email: str,
    account_id: str | None,
) -> None:
    """Replace an entry's persisted tokens with freshly validated ones.

    Used by reauth/reconfigure so the reloaded entry does not retry a stale
    refresh token. Dispense idempotency state is preserved only when the
    identity is unchanged, mirroring ``HeroSession.async_initialize``.
    """
    store = Store[dict[str, Any]](hass, 1, _storage_key(entry_id), atomic_writes=True)
    identity = {"email": email.strip().lower(), "account_id": account_id or ""}
    async with _entry_storage_lock(hass, entry_id):
        saved = await store.async_load()
        state: dict[str, Any] = (
            dict(saved)
            if isinstance(saved, dict) and saved.get("identity") == identity
            else {"identity": identity}
        )
        state["tokens"] = tokens.as_dict()
        await store.async_save(state)


class HeroSession:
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
        self._hass, self._entry_id, self._email, self._password, self.account_id = (
            hass,
            entry_id,
            email,
            password,
            account_id,
        )
        self._device_tz: tzinfo | None = device_tz
        self._identity = {
            "email": email.strip().lower(),
            "account_id": account_id or "",
        }
        self._store = Store[dict[str, Any]](
            hass, 1, _storage_key(entry_id), atomic_writes=True
        )
        self._persist = persist
        # Hero's authentication cookies must not be shared with Home Assistant.
        # auto_cleanup is False so async_close() always owns detach(); otherwise a
        # persistent entry would only close the session on Home Assistant stop and
        # leak a clientsession across reloads (options changes, etc.).
        self._http = async_create_clientsession(
            hass,
            cookie_jar=aiohttp.CookieJar(),
            timeout=aiohttp.ClientTimeout(total=25),
            auto_cleanup=False,
        )
        self._auth = HeroAuthClient(self._http)
        self._tokens: HeroTokens | None = None
        self._last_dispense_id: str | None = None
        self._dispense_attempt: dict[str, str] | None = None
        self._dispense_journal: dict[str, dict[str, Any]] = {}
        self._as_needed_dispense_attempts: dict[str, dict[str, Any]] = {}
        self.client: HeroCloudClient | None = None
        self._lock = asyncio.Lock()
        self._state_lock = asyncio.Lock()
        self._as_needed_state_lock = asyncio.Lock()

    @property
    def tokens(self) -> HeroTokens | None:
        """Return the current token set (used to hand validated tokens to an entry)."""
        return self._tokens

    @property
    def device_tz(self) -> tzinfo | None:
        return getattr(self, "_device_tz", None)

    @device_tz.setter
    def device_tz(self, value: tzinfo | None) -> None:
        self._device_tz = value
        if value is not None:
            journal = self._get_journal()
            for sched_str, entry in journal.items():
                if isinstance(entry, dict) and "expires_at" not in entry:
                    exp = self._compute_expiry(sched_str, device_tz=value)
                    if exp is not None:
                        entry["expires_at"] = exp

    def _compute_expiry(
        self, sched_str: str, device_tz: tzinfo | None = None
    ) -> float | None:
        """Compute the absolute expiration timestamp for a scheduled dose identifier."""
        try:
            parsed = datetime.fromisoformat(
                sched_str.replace("Z", "+00:00").replace(" ", "T")
            )
            if parsed.tzinfo is not None:
                return parsed.timestamp() + DISPENSE_LATE_WINDOW.total_seconds()
            tz = device_tz or self.device_tz
            if tz is not None:
                aware = parsed.replace(tzinfo=tz)
                return aware.timestamp() + DISPENSE_LATE_WINDOW.total_seconds()
        except Exception:
            pass
        return None

    async def async_initialize(self) -> HeroCloudClient:
        self._tokens = None
        saved = (await self._store.async_load() or {}) if self._persist else {}
        saved_identity = saved.get("identity") if isinstance(saved, dict) else None
        identity_matches = saved_identity == self._current_identity()
        if identity_matches:
            try:
                self._tokens = HeroTokens.from_dict(saved["tokens"])
            except KeyError, TypeError, ValueError:
                pass
        journal = saved.get("dispense_journal") if isinstance(saved, dict) else None
        if identity_matches and isinstance(journal, dict):
            self._dispense_journal = {}
            for k, v in journal.items():
                if isinstance(k, str) and isinstance(v, dict) and "status" in v:
                    record: dict[str, Any] = {
                        "status": v["status"],
                        "recorded_at": float(v.get("recorded_at", 0)),
                    }
                    if "expires_at" in v and isinstance(v["expires_at"], (int, float)):
                        record["expires_at"] = float(v["expires_at"])
                    else:
                        exp = self._compute_expiry(k)
                        if exp is not None:
                            record["expires_at"] = exp
                    self._dispense_journal[k] = record
        else:
            self._dispense_journal = {}

        if identity_matches:
            self._as_needed_dispense_attempts = _normalize_as_needed_attempts(
                saved.get("as_needed_dispense_attempts")
            )
        else:
            self._as_needed_dispense_attempts = {}

        # Backward compatibility migration for legacy keys:
        if identity_matches:
            last_dispense_id = (
                saved.get("last_dispense_id") if isinstance(saved, dict) else None
            )
            if (
                isinstance(last_dispense_id, str)
                and last_dispense_id not in self._dispense_journal
            ):
                rec: dict[str, Any] = {
                    "status": "completed",
                    "recorded_at": time.time(),
                }
                exp = self._compute_expiry(last_dispense_id)
                if exp is not None:
                    rec["expires_at"] = exp
                self._dispense_journal[last_dispense_id] = rec
            attempt = saved.get("dispense_attempt") if isinstance(saved, dict) else None
            if (
                isinstance(attempt, dict)
                and attempt.get("state") == "outcome_unknown"
                and isinstance(attempt.get("scheduled_datetime"), str)
            ):
                sched = attempt["scheduled_datetime"]
                if sched not in self._dispense_journal:
                    rec = {
                        "status": "outcome_unknown",
                        "recorded_at": time.time(),
                    }
                    exp = self._compute_expiry(sched)
                    if exp is not None:
                        rec["expires_at"] = exp
                    self._dispense_journal[sched] = rec

        self._prune_dispense_journal()
        self._prune_as_needed_dispense_attempts()
        self._sync_legacy_fields()
        await self._async_ensure_tokens()
        assert self._tokens
        self.client = HeroCloudClient(
            self._http, self._tokens.access_token, self.account_id
        )
        return self.client

    def _get_journal(self) -> dict[str, dict[str, Any]]:
        """Return internal journal dict, initializing if bypassed by mocks."""
        if not hasattr(self, "_dispense_journal") or self._dispense_journal is None:
            self._dispense_journal = {}
        return self._dispense_journal

    def _get_as_needed_attempts(self) -> dict[str, dict[str, Any]]:
        """Return the PRN attempt map, initializing it for test shims if needed."""
        if (
            not hasattr(self, "_as_needed_dispense_attempts")
            or self._as_needed_dispense_attempts is None
        ):
            self._as_needed_dispense_attempts = {}
        return self._as_needed_dispense_attempts

    def _prune_as_needed_dispense_attempts(self) -> None:
        """Retain handled PRN request IDs for 48 hours after handling them.

        An unresolved outcome is never expired automatically; it stays pending
        until a completion or explicit acknowledgement is persisted.
        """
        self._prune_as_needed_attempt_map(self._get_as_needed_attempts())

    @staticmethod
    def _prune_as_needed_attempt_map(
        attempts: dict[str, dict[str, Any]],
    ) -> None:
        now_ts = time.time()
        for request_id, record in list(attempts.items()):
            if not isinstance(record, dict):
                continue
            status = record.get("status")
            if not isinstance(status, str) or status not in {
                "completed",
                "acknowledged",
            }:
                continue
            recorded_at = record.get("recorded_at")
            if not isinstance(recorded_at, (int, float)) or isinstance(
                recorded_at, bool
            ):
                continue
            if now_ts > recorded_at + AS_NEEDED_DISPENSE_ATTEMPT_RETENTION_SECONDS:
                attempts.pop(request_id, None)

    @property
    def dispense_journal(self) -> dict[str, dict[str, Any]]:
        """Return a copy of the current in-memory dispense journal."""
        self._prune_dispense_journal()
        return dict(self._get_journal())

    def _sync_legacy_fields(self) -> None:
        """Synchronize legacy single-marker attributes for backward compatibility."""
        journal = self._get_journal()
        completed = [
            (v.get("recorded_at", 0), k)
            for k, v in journal.items()
            if v.get("status") == "completed"
        ]
        self._last_dispense_id = max(completed)[1] if completed else None

        unknowns = [
            (v.get("recorded_at", 0), k)
            for k, v in journal.items()
            if v.get("status") == "outcome_unknown"
        ]
        if unknowns:
            latest_unknown_dose = max(unknowns)[1]
            self._dispense_attempt = {
                "state": "outcome_unknown",
                "scheduled_datetime": latest_unknown_dose,
            }
        else:
            self._dispense_attempt = None

    def _prune_dispense_journal(self) -> None:
        """Prune records older than scheduled_datetime + DISPENSE_LATE_WINDOW."""
        now_ts = time.time()
        to_delete: list[str] = []
        journal = self._get_journal()
        for sched_str, entry in journal.items():
            if not isinstance(entry, dict):
                continue
            expire_ts = entry.get("expires_at")
            if expire_ts is None:
                expire_ts = self._compute_expiry(sched_str)
                if expire_ts is not None:
                    entry["expires_at"] = expire_ts

            if expire_ts is not None:
                if now_ts > expire_ts:
                    to_delete.append(sched_str)
            else:
                recorded_at = entry.get("recorded_at", 0)
                if isinstance(recorded_at, (int, float)) and recorded_at > 0:
                    if now_ts > recorded_at + 172800:
                        to_delete.append(sched_str)
        for k in to_delete:
            journal.pop(k, None)

    def _build_state_snapshot(self) -> dict[str, Any]:
        """Build a sanitized snapshot of the current in-memory session state."""
        state: dict[str, Any] = {}
        if getattr(self, "_tokens", None):
            state["tokens"] = self._tokens.as_dict()
        if getattr(self, "_identity", None):
            state["identity"] = self._identity
        self._prune_dispense_journal()
        self._prune_as_needed_dispense_attempts()
        self._sync_legacy_fields()
        if self._dispense_journal:
            state["dispense_journal"] = self._dispense_journal
        as_needed_attempts = _normalize_as_needed_attempts(
            self._get_as_needed_attempts()
        )
        if as_needed_attempts:
            # Each PRN record contains only a status and timestamp; the opaque
            # Home Assistant context ID is the map key.
            state["as_needed_dispense_attempts"] = as_needed_attempts
        if self._last_dispense_id:
            state["last_dispense_id"] = self._last_dispense_id
        if self._dispense_attempt:
            state["dispense_attempt"] = self._dispense_attempt
        return state

    async def _async_save_state(self) -> None:
        """Atomically persist all session state without clobbering sibling fields."""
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
        """Save PRN records and read them back to verify durable storage.

        Home Assistant's Store can log and swallow write/serialization errors, and
        can defer writes during shutdown. The PRN start path must verify its record
        through Store's public API before allowing the Hero command to proceed.
        """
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
        """Merge PRN changes into current persisted state and verify read-back."""
        if is_ha_store and getattr(hass, "is_stopping", False):
            raise HeroDispenseJournalError(
                "Cannot verify PRN storage while Home Assistant is stopping"
            )

        saved = await self._store.async_load()
        empty_storage = saved is None or saved == {}
        if empty_storage:
            state = self._build_state_snapshot()
            persisted_records: dict[str, dict[str, Any]] = {}
        elif (
            not isinstance(saved, dict)
            or saved.get("identity") != self._current_identity()
        ):
            raise HeroDispenseJournalError(
                "PRN storage verification found a different session identity"
            )
        else:
            # Preserve tokens, scheduled-dose journals, and legacy fields as they
            # exist on disk. A token update may have been saved by another writer.
            state = dict(saved)
            persisted_records = _normalize_as_needed_attempts(
                saved.get("as_needed_dispense_attempts")
            )
        self._prune_as_needed_attempt_map(persisted_records)

        for request_id, expected in expected_records.items():
            existing = persisted_records.get(request_id)
            status = expected.get("status")
            if not empty_storage and status == "outcome_unknown":
                if existing is not None or any(
                    record.get("status") == "outcome_unknown"
                    for record in persisted_records.values()
                ):
                    raise HeroDispenseJournalError(
                        "A PRN dispense request is already pending or handled"
                    )
            elif not empty_storage and status == "acknowledged":
                if not existing or existing.get("status") != "outcome_unknown":
                    raise HeroDispenseJournalError(
                        "The PRN attempt is no longer awaiting acknowledgement"
                    )
            elif (
                not empty_storage
                and existing
                and existing.get("status")
                in {
                    "completed",
                    "acknowledged",
                }
            ):
                raise HeroDispenseJournalError(
                    "The PRN dispense request has already been handled"
                )
            persisted_records[request_id] = dict(expected)

        self._prune_as_needed_attempt_map(persisted_records)
        if persisted_records:
            state["as_needed_dispense_attempts"] = persisted_records
        else:
            state.pop("as_needed_dispense_attempts", None)
        await self._store.async_save(state)
        if is_ha_store and getattr(hass, "is_stopping", False):
            raise HeroDispenseJournalError(
                "PRN storage write was deferred during Home Assistant shutdown"
            )

        verified = await self._store.async_load()
        if is_ha_store and getattr(hass, "is_stopping", False):
            raise HeroDispenseJournalError(
                "Cannot verify PRN storage while Home Assistant is stopping"
            )
        if (
            not isinstance(verified, dict)
            or verified.get("identity") != self._current_identity()
        ):
            raise HeroDispenseJournalError(
                "PRN storage verification found a different session identity"
            )
        verified_records = verified.get("as_needed_dispense_attempts")
        if not isinstance(verified_records, dict):
            raise HeroDispenseJournalError(
                "PRN storage verification did not find the attempt journal"
            )
        for request_id, expected in expected_records.items():
            actual = verified_records.get(request_id)
            if (
                not isinstance(actual, dict)
                or set(actual) != {"status", "recorded_at"}
                or actual != expected
            ):
                raise HeroDispenseJournalError(
                    "PRN storage verification did not match the saved attempt"
                )
        self._as_needed_dispense_attempts = _normalize_as_needed_attempts(
            verified_records
        )

    def _current_identity(self) -> dict[str, str]:
        """Return normalized non-secret identity metadata, including test shims."""
        return getattr(
            self,
            "_identity",
            {
                "email": getattr(self, "_email", "").strip().lower(),
                "account_id": getattr(self, "account_id", None) or "",
            },
        )

    async def _async_ensure_tokens(
        self, *, force_refresh: bool = False, force_login: bool = False
    ) -> None:
        async with self._lock:
            if (
                not force_refresh
                and not force_login
                and self._tokens
                and time.time()
                < self._tokens.created_at + self._tokens.expires_in - 300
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
            except HeroAuthenticationError:
                if not force_login and self._email and self._password:
                    # The stored grant is dead; never retry it on a later start.
                    self._tokens = None
                    try:
                        tokens = await self._auth.login_with_password(
                            self._email, self._password
                        )
                    except HeroAuthenticationError:
                        await self._async_save_state()
                        raise
                else:
                    raise
            self._tokens = tokens
            await self._async_save_state()
            if self.client:
                self.client.set_tokens(tokens.access_token)

    async def async_execute(
        self, operation: Callable[[HeroCloudClient], Awaitable[Any]]
    ) -> Any:
        await self._async_ensure_tokens()
        assert self.client
        try:
            return await operation(self.client)
        except HeroAuthenticationError:
            try:
                await self._async_ensure_tokens(force_refresh=True)
            except HeroAuthenticationError:
                await self._async_ensure_tokens(force_login=True)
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
        entry: dict[str, Any] = {
            "status": "completed",
            "recorded_at": time.time(),
        }
        exp = expires_at or self._compute_expiry(identifier, device_tz=device_tz)
        if exp is not None:
            entry["expires_at"] = exp
        self._get_journal()[identifier] = entry
        await self._async_save_state()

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
            return
        entry: dict[str, Any] = {
            "status": "outcome_unknown",
            "recorded_at": time.time(),
        }
        exp = expires_at or self._compute_expiry(
            scheduled_datetime, device_tz=device_tz
        )
        if exp is not None:
            entry["expires_at"] = exp
        self._get_journal()[scheduled_datetime] = entry
        await self._async_save_state()

    async def async_dispense_outcome_unknown(self, scheduled_datetime: str) -> bool:
        if not self._persist:
            return False
        entry = self._get_journal().get(scheduled_datetime)
        return bool(entry and entry.get("status") == "outcome_unknown")

    def is_dispense_blocked(self, scheduled_datetime: str) -> tuple[bool, str | None]:
        """Check whether a dose is blocked by recent completed or unknown state."""
        self._prune_dispense_journal()
        entry = self._get_journal().get(scheduled_datetime)
        if not entry:
            return False, None
        status = entry.get("status")
        if status == "completed":
            return True, "duplicate_recent_dose"
        if status == "outcome_unknown":
            return True, "dispense_outcome_unknown"
        return False, None

    @property
    def as_needed_dispense_pending(self) -> bool:
        """Return whether any PRN request still has an unknown outcome."""
        return any(
            isinstance(record, dict) and record.get("status") == "outcome_unknown"
            for record in self._get_as_needed_attempts().values()
        )

    def as_needed_dispense_block_reason(self, request_id: str) -> str | None:
        """Return the reason a PRN request ID cannot be opened again."""
        self._prune_as_needed_dispense_attempts()
        attempts = self._get_as_needed_attempts()
        record = attempts.get(request_id)
        if record:
            status = record.get("status") if isinstance(record, dict) else None
            if status == "outcome_unknown":
                return "as_needed_dispense_outcome_unknown"
            if isinstance(status, str) and status in {"completed", "acknowledged"}:
                return "duplicate_as_needed_dispense"
        if self.as_needed_dispense_pending:
            return "as_needed_dispense_outcome_unknown"
        return None

    def _get_as_needed_state_lock(self) -> asyncio.Lock:
        if not hasattr(self, "_as_needed_state_lock"):
            self._as_needed_state_lock = asyncio.Lock()
        return self._as_needed_state_lock

    async def async_mark_as_needed_dispense_start_sent(self, request_id: str) -> None:
        """Persist a PRN request as outcome-unknown before sending it to Hero."""
        if not getattr(self, "_persist", False):
            raise HeroDispenseJournalError(
                "Persistent storage is required before a PRN dispense can start"
            )
        if not isinstance(request_id, str) or not request_id:
            raise HeroDispenseJournalError("A PRN request ID is required")

        async with self._get_as_needed_state_lock():
            self._prune_as_needed_dispense_attempts()
            attempts = self._get_as_needed_attempts()
            existing = attempts.get(request_id)
            if existing is not None:
                if existing.get("status") == "outcome_unknown":
                    reason = "as_needed_dispense_outcome_unknown"
                else:
                    reason = "duplicate_as_needed_dispense"
                raise HeroDispenseJournalError(
                    f"PRN dispense request is blocked: {reason}"
                )
            if self.as_needed_dispense_pending:
                raise HeroDispenseJournalError(
                    "Another PRN dispense has an unresolved outcome"
                )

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
                # The caller will not send the command when this method raises.
                attempts.pop(request_id, None)
                raise HeroDispenseJournalError(
                    "Could not persist the PRN dispense attempt"
                ) from err

    async def async_complete_as_needed_dispense(self, request_id: str) -> None:
        """Persist that a PRN request was handled and clear its pending status."""
        if not getattr(self, "_persist", False):
            raise HeroDispenseJournalError(
                "Persistent storage is required to complete a PRN dispense"
            )
        if not isinstance(request_id, str) or not request_id:
            raise HeroDispenseJournalError("A PRN request ID is required")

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
            except asyncio.CancelledError:
                attempts[request_id] = {
                    "status": "outcome_unknown",
                    "recorded_at": (
                        existing.get("recorded_at", time.time())
                        if previous_unknown and isinstance(existing, dict)
                        else time.time()
                    ),
                }
                raise
            except Exception as err:
                # A failed completion write must leave the request blocked in memory.
                attempts[request_id] = {
                    "status": "outcome_unknown",
                    "recorded_at": (
                        existing.get("recorded_at", time.time())
                        if previous_unknown and isinstance(existing, dict)
                        else time.time()
                    ),
                }
                raise HeroDispenseJournalError(
                    "Could not persist PRN dispense completion"
                ) from err

    async def async_acknowledge_as_needed_dispense(self) -> bool:
        """Acknowledge all unresolved PRN outcomes after manual reconciliation.

        Handled request IDs remain deduplicated for 48 hours from acknowledgement.
        """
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
                # Keep unresolved attempts blocking new commands until the
                # acknowledgement itself has been durably saved.
                attempts.update(unknowns)
                raise HeroDispenseJournalError(
                    "Could not persist PRN dispense acknowledgement"
                ) from err
            return True

    async def async_close(self) -> None:
        """Close the per-entry HTTP session (including on config-entry reload)."""
        if self._http is not None:
            self._http.detach()
            self._http = None
        return None
