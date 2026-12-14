# Contributing

Use the devcontainer (VS Code: **Dev Containers: Reopen in Container**) or a local Python 3.14.2 or newer, Git, and uv. The development environment and dependencies are managed via `pyproject.toml` and locked in `uv.lock`. Sync the environment with `uv sync --locked` and update dependencies with `uv lock`.

## Architecture & Development Policy

`ha-herohealth` depends on [`herohealth`](https://github.com/andrewtryder/py-herohealth) pinned in `custom_components/hero_health/manifest.json`, `pyproject.toml`, and `uv.lock`.

- **Hero API, OAuth, WebSocket, and safety logic** belong in `py-herohealth`.
- **Home Assistant lifecycle, config flows, entities, coordinator, services, and `Store` adapters** belong in `ha-herohealth`.
- **Never commit** `git+https://`, branch references, or local `[tool.uv.sources]` path overrides in `pyproject.toml`, `manifest.json`, or `uv.lock`.

## Cross-Repository Local Development

To test `ha-herohealth` against an unpublished local `py-herohealth` checkout without mutating `manifest.json`, `pyproject.toml`, or `uv.lock`:

```bash
./scripts/test-local-sdk.sh
```

Set `HEROHEALTH_LOCAL_PATH=/path/to/py-herohealth` if `py-herohealth` is not located at `../py-herohealth`.

## Local Validation Contract

The portfolio standard validation interface executes the entire local test, linting, pin consistency, and hygiene contract:

```bash
./scripts/validate-local.sh
```

Pre-commit git hooks can be installed via:

```bash
pre-commit install
```

Individual checks can also be run directly:

```bash
python scripts/check_sdk_pin.py
ruff check .
ruff format --check .
pytest
pre-commit run --all-files
```

Pytest runs in offline isolation with `-m "not live"` and enforces a strict `>=95%` component statement coverage gate. Start local Home Assistant at `http://localhost:8123` with `scripts/run-ha-dev`; it pins Home Assistant 2026.8.3. Configure Hero through the UI and test the real config flow there manually. The `.ha-dev/` directory is sensitive: Home Assistant can persist real integration credentials in it. Docker Hassfest can be run with `docker run --rm -v "$PWD:/github/workspace" ghcr.io/home-assistant/hassfest`.

## Development-only live Hero smoke test

The optional smoke test contacts the real Hero service using read-only endpoints via `herohealth.AsyncHeroClient`. It is development tooling only and does not replace manual config-flow testing in the Home Assistant UI.

```sh
cp .env.example .env.local
# fill credentials
scripts/live-smoke
```

Keep `.env.local` private. It requires `HERO_EMAIL` and `HERO_PASSWORD`; if account discovery returns more than one account, set `HERO_ACCOUNT_ID` to one of the discovered account IDs and run the command again. `.env.local`, `.ha-dev/`, `.storage/`, databases, and logs are ignored and must never be committed.

Pull-request titles use lower-case Conventional Commits. Release Please prepares releases and updates the integration manifest; do not manually publish releases. See [docs/porting-notes.md](docs/porting-notes.md) for architecture and SDK migration notes.
