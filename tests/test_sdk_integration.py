"""Tests for HA SDK pin consistency check and HAStoreAdapter."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
from unittest.mock import AsyncMock

import pytest

from custom_components.hero_health.session import HAStoreAdapter

_SCRIPT = Path(__file__).parents[1] / "scripts" / "check_sdk_pin.py"
_SPEC = importlib.util.spec_from_file_location("check_sdk_pin", _SCRIPT)
assert _SPEC and _SPEC.loader
check_sdk_pin = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(check_sdk_pin)


def _write_pin_repo(
    root: Path,
    *,
    manifest_req: str = "herohealth==0.3.0",
    pyproject_dep: str = "herohealth==0.3.0",
    lock_version: str = "0.3.0",
    lock_registry: str | None = "https://pypi.org/simple",
    uv_source_override: bool = False,
) -> None:
    manifest_dir = root / "custom_components" / "hero_health"
    manifest_dir.mkdir(parents=True)
    (manifest_dir / "manifest.json").write_text(
        json.dumps({"domain": "hero_health", "requirements": [manifest_req]}),
        encoding="utf-8",
    )
    extra = (
        '\n[tool.uv.sources]\nherohealth = { path = "../py-herohealth" }\n'
        if uv_source_override
        else ""
    )
    (root / "pyproject.toml").write_text(
        '[project]\nname = "ha-herohealth"\n'
        f'dependencies = [\n  "{pyproject_dep}",\n]\n{extra}',
        encoding="utf-8",
    )
    source_line = (
        f'source = {{ registry = "{lock_registry}" }}'
        if lock_registry
        else 'source = { editable = "../py-herohealth" }'
    )
    (root / "uv.lock").write_text(
        'version = 1\n\n[[package]]\nname = "herohealth"\n'
        f'version = "{lock_version}"\n{source_line}\n',
        encoding="utf-8",
    )


def test_verify_sdk_pin_accepts_consistent_pin(tmp_path: Path):
    _write_pin_repo(tmp_path)
    assert check_sdk_pin.verify_sdk_pin(tmp_path) == "0.3.0"


@pytest.mark.parametrize(
    "kwargs",
    [
        {"manifest_req": "herohealth>=0.3.0"},
        {"pyproject_dep": "herohealth==0.2.1"},
        {"lock_version": "0.2.1"},
        {"lock_registry": None},
        {"uv_source_override": True},
    ],
)
def test_verify_sdk_pin_rejects_mismatches_or_local_sources(tmp_path: Path, kwargs):
    _write_pin_repo(tmp_path, **kwargs)
    with pytest.raises(ValueError):
        check_sdk_pin.verify_sdk_pin(tmp_path)


def test_verify_sdk_pin_skip_lock_check(tmp_path: Path):
    _write_pin_repo(tmp_path, lock_version="0.0.0")
    assert check_sdk_pin.verify_sdk_pin(tmp_path, skip_lock_check=True) == "0.3.0"


async def test_ha_store_adapter_wraps_store(hass):
    raw_store = AsyncMock()
    raw_store.async_load.return_value = {"identity": {"email": "a", "account_id": "1"}}
    adapter = HAStoreAdapter(raw_store, hass=hass, entry_id="entry-1")
    assert await adapter.load() == {"identity": {"email": "a", "account_id": "1"}}
    await adapter.save({"hello": "world"})
    raw_store.async_save.assert_awaited_once_with({"hello": "world"})


async def test_hero_session_has_no_split_brain_sdk_persistence(hass):
    import time

    from herohealth import TokenSet

    from custom_components.hero_health.session import HeroSession

    session = HeroSession(hass, "split-brain-entry", "u@example.invalid", "pw", "acc-1")
    session._tokens = TokenSet(
        "acc-tok", "ref-tok", expires_at=time.time() + 60, oauth_client_id=None
    )
    session._sdk.tokens = session._tokens
    session._sdk._store_loaded = True
    await session.async_mark_dispense_start_sent("2099-01-01T08:00:00+00:00")
    await session.async_mark_as_needed_dispense_start_sent("prn-req-1")

    before = await session._store.async_load()
    assert before is not None
    assert "dispense_journal" in before
    assert "as_needed_dispense_attempts" in before

    # SDK instance must NOT overwrite HA Store during its own state/persistence checks
    assert session._sdk._persist_tokens is False
    await session._sdk.save_persisted_state()
    after = await session._store.async_load()
    assert after == before
    await session.async_close()
