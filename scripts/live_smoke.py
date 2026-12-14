#!/usr/bin/env python3
"""Development-only, read-only smoke test for the live Hero protocol."""

from __future__ import annotations

import asyncio
import os
import sys
from collections.abc import Mapping, Sequence
from datetime import date
from typing import Any

import aiohttp
from herohealth import (
    AsyncHeroClient,
    AuthError,
    HeroApiError,
    HeroConnectionError,
    HeroError,
    RateLimitError,
)


class LiveSmokeError(Exception):
    """A safe, user-actionable live smoke failure."""


def _accounts_from_response(payload: Any) -> list[Mapping[str, Any]]:
    """Normalize the account-list response without retaining account details."""
    accounts = (
        payload
        if isinstance(payload, list)
        else payload.get("results", [])
        if isinstance(payload, Mapping)
        else []
    )
    if not isinstance(accounts, list):
        raise LiveSmokeError("Hero returned an invalid account list.")
    return [account for account in accounts if isinstance(account, Mapping)]


def select_account_id(
    accounts: Sequence[Mapping[str, Any]], requested_account_id: str | None
) -> str:
    """Choose the sole account or validate the explicitly requested one."""
    account_ids = [
        str(account["account_id"]) for account in accounts if account.get("account_id")
    ]
    if not account_ids:
        raise LiveSmokeError("Hero returned no usable accounts.")
    if len(account_ids) == 1:
        return account_ids[0]
    if not requested_account_id:
        raise LiveSmokeError(
            "Multiple Hero accounts found; set HERO_ACCOUNT_ID in .env.local."
        )
    if requested_account_id not in account_ids:
        raise LiveSmokeError("HERO_ACCOUNT_ID did not match a discovered Hero account.")
    return requested_account_id


def _list_at(mapping: Any, key: str) -> list[Any]:
    return (
        mapping.get(key, [])
        if isinstance(mapping, Mapping) and isinstance(mapping.get(key), list)
        else []
    )


def structural_counts(config: Any, doses: Any) -> tuple[int, int, int]:
    """Return only non-sensitive response structure counts."""
    configured_slots = len(
        _list_at(
            config.get("config", {}) if isinstance(config, Mapping) else {}, "pills"
        )
    )
    slots_returned = 0
    dose_groups = 0
    for day in _list_at(doses, "dates"):
        for slot in _list_at(day, "times"):
            slots_returned += 1
            dose_groups += len(_list_at(slot, "doses"))
    return slots_returned, configured_slots, dose_groups


SAFE_SCHEMA_KEYS = frozenset(
    {
        "config",
        "pills",
        "hero_pill_id",
        "max_doses",
        "in_vacation_mode",
        "dates",
        "times",
        "doses",
        "stats",
        "results",
        "device",
        "device_id",
        "serial",
        "serial_number",
        "firmware",
        "hw_version",
        "model",
        "scheduled_datetime",
    }
)


def schema_lines(payload: Any, prefix: str = "") -> list[str]:
    """Describe JSON shape without ever rendering a remote value."""
    if isinstance(payload, Mapping):
        lines = [f"{prefix or '<root>'}: dict"]
        for key, value in payload.items():
            name = str(key) if key in SAFE_SCHEMA_KEYS else "<key>"
            path = f"{prefix}.{name}" if prefix else name
            lines.extend(schema_lines(value, path))
        return lines
    if isinstance(payload, list):
        lines = [f"{prefix}: list ({len(payload)})"]
        for item in payload:
            lines.extend(schema_lines(item, f"{prefix}[]"))
        return lines
    return [f"{prefix}: {type(payload).__name__}"]


async def async_run() -> list[str]:
    """Authenticate and run only approved read-only Hero REST calls."""
    email = os.environ.get("HERO_EMAIL")
    password = os.environ.get("HERO_PASSWORD")
    if not email or not password:
        raise LiveSmokeError("HERO_EMAIL and HERO_PASSWORD are required.")

    schema_mode = os.environ.get("HERO_SMOKE_SCHEMA") == "1"
    async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar()) as http:
        client = AsyncHeroClient(
            email=email,
            password=password,
            session=http,
            auth_session=http,
            persist_tokens=False,
            load_dotenv=False,
            use_env=False,
        )
        await client.ensure_auth()
        accounts = await client.discover_accounts()
        client.account_id = select_account_id(
            accounts, os.environ.get("HERO_ACCOUNT_ID")
        )

        offline = await client.device.check_offline()
        status = await client.user.status()
        config = await client.device.last_d2d_config()
        doses = await client.home.doses()
        events = await client.home.events()
        stats = await client.insights.stats(date=date.today().isoformat())
        schedules = await client.meds.pills_by_schedules() if schema_mode else None
        flags = await client.user.flags() if schema_mode else None

    slots, configured_slots, dose_groups = structural_counts(config, doses)
    report = [
        "Authentication: OK",
        f"Accounts: {len(accounts)}",
        "Status: OK",
        f"Slots returned: {slots}",
        f"Configured slots: {configured_slots}",
        f"Dose groups: {dose_groups}",
        "Events: OK",
        "Stats: OK",
        "Read-only smoke test completed successfully.",
    ]
    if schema_mode:
        for label, payload in (
            ("offline", offline),
            ("user_status", status),
            ("user_flags", flags),
            ("last_d2d_config", config),
            ("home_screen_doses", doses),
            ("pills_by_schedules", schedules),
            ("events", events),
            ("stats", stats),
        ):
            report.append(f"{label}:")
            report.extend(f"  {line}" for line in schema_lines(payload))
    return report


def main() -> int:
    """Run the smoke test without exposing remote responses or secrets."""
    try:
        for line in asyncio.run(async_run()):
            print(line)
    except RateLimitError:
        print(
            "Live smoke test failed: Hero rate limited requests.",
            file=sys.stderr,
        )
        return 1
    except AuthError:
        print("Live smoke test failed: Hero authentication failed.", file=sys.stderr)
        return 1
    except HeroConnectionError:
        print("Live smoke test failed: unable to connect to Hero.", file=sys.stderr)
        return 1
    except HeroApiError, LiveSmokeError:
        print(
            "Live smoke test failed: Hero returned an invalid response.",
            file=sys.stderr,
        )
        return 1
    except HeroError:
        print("Live smoke test failed: Hero request failed.", file=sys.stderr)
        return 1
    except Exception:
        print("Live smoke test failed unexpectedly.", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
