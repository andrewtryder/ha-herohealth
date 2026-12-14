# Hero Health agent guidance

Hero Health is an unofficial Home Assistant integration built on top of the canonical [`herohealth`](https://github.com/andrewtryder/py-herohealth) Python SDK (`ha-herohealth -> herohealth -> HeroConnect API`).

## Repository Scope & Ownership Policy

- **SDK-first rule**: All HeroConnect API endpoints, OAuth PKCE/refresh logic, account discovery, WebSocket dispensing state machines, dispensing safety rules, journal schemas, and Hero data models belong in `py-herohealth`.
- **Home Assistant scope**: `ha-herohealth` owns config/reauth/reconfigure flows, coordinator polling, entities/sensors/binary_sensors/buttons/events, device registry integration, admin-gated HA services, diagnostics, translations, and the thin `HAStoreAdapter` / `HeroSession` adapter.
- Do not duplicate Hero protocol, endpoint URLs, or WebSocket state-machine code inside `ha-herohealth`. Home Assistant-specific fixes should not require SDK releases unless shared protocol/safety behavior changes.

## Safety & Security Rules

- Remote dispense is safety-sensitive. Never commit Hero credentials, tokens, cookies, account IDs, or real medication data.
- Use Conventional Commits. Before considering a change complete, run Ruff, pytest (with >=95% coverage), `check_sdk_pin.py`, pre-commit, and applicable validation.
- The historical Worker repository is reference-only and must never be modified from this project.
