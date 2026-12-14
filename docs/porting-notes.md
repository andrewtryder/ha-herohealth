# Porting notes

`cloudflare-hero` is a behavioral reference only; it was not altered.

| Worker concept | Home Assistant replacement |
|---|---|
| `HeroSession` | Per-config-entry `HeroSession` with isolated aiohttp cookies |
| KV tokens/account | HA encrypted/private config entry and per-entry `Store` |
| `/api/status` | connectivity entity and device registry |
| `/api/medications` | low-medications and stable physical-slot entities |
| `/api/stats` | adherence, taken, and missed sensors |
| `/api/events` | coordinator activity snapshot |
| `/api/dispense` | `hero_health.dispense_scheduled_dose` service |
| Hono/dashboard/middleware | config entry, coordinator, native entities |
| Wrangler/Access/KV | removed |

The HeroConnect REST endpoints, OAuth PKCE/refresh protocol, account discovery, WebSocket dispense state machines, eligibility windows, recurring schedule calculations, dose-event normalization, and dispense journal rules now live canonically in [`py-herohealth`](https://github.com/andrewtryder/py-herohealth) (`herohealth` on PyPI).

`ha-herohealth` consumes `herohealth` as an exact-pinned PyPI dependency (`manifest.json` + `pyproject.toml` + `uv.lock`) and retains Home Assistant-specific adapters:

- `custom_components/hero_health/session.py`: `HAStoreAdapter` (wrapping HA's `Store` and per-entry asyncio storage lock) and `HeroSession` (owning the isolated `async_create_clientsession(..., cookie_jar=aiohttp.CookieJar(), auto_cleanup=False)` lifecycle).
- `custom_components/hero_health/dispense.py`, `schedule.py`, `dose_events.py`, `entity.py`: thin Home Assistant timezone (`dt_util.get_default_time_zone()`) wrappers over `herohealth.eligibility`, `herohealth.schedule`, `herohealth.events`, and `herohealth.models`.

## Dependency boundaries

The supported Home Assistant baseline is 2026.8.3. The integration manifest
pins `herohealth==0.3.0`; Home Assistant supplies its own runtime and shared
dependencies, so the SDK's dependency ranges must also be compatible with the
versions in that baseline. The standalone SDK declares `aiohttp>=3.14.0,<4`,
`httpx>=0.28.1,<1`, `python-dotenv>=1.2.4,<2`, `websockets>=17.4,<18`, and
`filelock>=4.3.1,<5`. These are SDK runtime requirements, not additional direct
integration manifest requirements.

The integration's development environment separately pins pytest, the Home
Assistant custom-component test package, Ruff, pre-commit, and other test
tools in `pyproject.toml` and `uv.lock`. Those development dependencies are not
installed by the integration manifest. The SDK has its own optional development
dependencies and independently tests its minimum and latest supported runtime
dependencies; those test tools are not SDK runtime requirements.

Protocol discovery must use the read-only `HERO_SMOKE_SCHEMA=1 scripts/live-smoke` tool (backed by `herohealth.AsyncHeroClient`). It reports response shape only and must never be extended to invoke dispense or any mutation endpoint.

The Worker explicit-account query-string bug is corrected: account selection is sent
only as `x-hero-account`. Naive Hero timestamps are interpreted in Home Assistant's
configured local timezone; offset-bearing timestamps retain their offsets.

## Physical Device Metadata and Schedule Fallback

- **Vacation mode** reads `in_vacation_mode` from `/frontend/user-flags/`.
  Android app functions `useCorrectFlags` (11765) and
  `AllFeaturesContextProvider` (11762) feed this field into the active vacation
  indicator. The integration accepts explicit Boolean values and leaves the
  sensor unavailable when the flag is missing, invalid, or the request fails.
  The schema smoke report includes the field name and type.
- **Device Registry Metadata**: Serial number, model code, and hardware family are
  read from confirmed `user-status` payload fields (`serial`, `device_manifest.model`,
  `device_manifest.family`). Home Assistant device registry identity remains
  account/config-entry based `(DOMAIN, entry_id/unique_id)` for compatibility.
- **Device Timezone**: Informational recurring schedule calculations resolve timezone
  from `user-status.device_timezone` if valid, falling back to Home Assistant's
  configured local timezone.
- **Permanent Schedule Fallback**: `pills-by-schedules` provides recurring weekly
  timetable rules. It is consumed strictly as an informational fallback for
  `Next scheduled dose` when no future dose exists in `home-screen-doses`.
- **Dispense Safety Isolation**: Recurring schedule data never feeds into
  dispense eligibility, availability, preflight, or dose selection. `home-screen-doses`
  plus Hero's WebSocket preflight remain authoritative for dispensing.
- **Pending Changes**: If Hero reports `pending_changes=true`, recurring schedule
  fallback is suppressed.
- **Recurrence Support**: Weekly `dow` rules are parsed; `every_x_days` recurrence is
  deliberately unsupported until a recurrence reference anchor date is confirmed.
- **Android Client Headers**: Mobile handshake headers (`x-hero-client: HeroApp;android-33;3.8.6`,
  `User-Agent: okhttp/4.9.2`) remain unchanged because read-only observation showed
  zero protocol drift.

## As-needed dispense feasibility

Hero documents remote as-needed (PRN) dispensing in its app for administrators.
The medication must have as-needed dispensing enabled and a configured daily
limit. [Hero Help Center](https://support.herohealth.com/en/articles/8020033-how-to-dispense-as-needed-prn-outside-schedule)

Scheduled dispense uses Hero's scheduled timestamp for eligibility, preflight,
start, and duplicate protection. As-needed dispense uses Hero's medication ID
and requires a fresh preflight with the allowed quantity and passcode status.
[Eligibility checks](../custom_components/hero_health/dispense.py) · [WebSocket client](../custom_components/hero_health/api/client.py)

The historical Worker checkout was unavailable during this assessment. The
porting records document scheduled dispense only.

### Android 3.14.0 request format

The Android app uses the front-end WebSocket dispense flow with the
`unscheduled_dose` type. Medication details passes the selected pill's
`hero_pill_id` into the dispense flow.

| WebSocket message `type` | Payload fields for as-needed dispense |
| --- | --- |
| `dispense_frontend_preflight_check` | `type` set to `unscheduled_dose`, `account_id`, `hero_pill_id` |
| `dispense_frontend_start` | `dispense_type` set to `unscheduled_dose`, `account_id`, `hero_pill_id`, `qty`, `passcode` |

The app reads `status`, `required_passcode`, and `max_unscheduled_qty` from
`dispense_frontend_preflight_status`. It uses the response to decide whether to
proceed, prompt for a passcode, and constrain the quantity selector. It listens
for `dispense_frontend_started` and `dispense_frontend_completed` after start.

Static evidence comes from the signed `com.herohealth.heroconnect` base APK,
version `3.14.0` and build `1733738679`. Its SHA-256 is
`5332491854015d90dd37e2371869f9ac479d4c38a387f590fa0ae51c7b7bb8e2`.
In `assets/index.android.bundle` (Hermes bytecode v98),
`AppDispenseStateMachineContextProvider` (function 19561) defines the preflight
and start senders (functions 35363 and 35364). `createDispenseMachine` (function
19740) handles the response. [APK listing](https://androidpot.net/apps/com.herohealth.heroconnect/download/1733738679)

The app's normal medication-details path uses `getDayToDayPills` (function
33533), which reads `/frontend/last-d2d-config/`. `BaseMedicationDetailsContainer`
(21576) selects the pill by slot, and `useSetMedicationDetailsScreenDispenseMachine`
(21577) reads its `hero_pill_id`. The integration resolves that ID from its fresh
dispenser inventory and preserves its original JSON type. The safe schema report
shows the field's presence and type when Hero supplies it. Server acceptance
and device rollout remain unverified by the offline tests.

`MedicationDetailsView` (21580) uses `max_doses` to gate its as-needed control
for a stored medication. Button discovery requires a loaded slot, a stable
`hero_pill_id`, and a positive integer `max_doses` in the inventory. A button
requests one pill and rechecks its medication on a fresh snapshot before
running Hero's preflight.

Both actions share the connection's dispense lock. The as-needed journal stores
Home Assistant request IDs, timestamps, and outcomes. Handled request IDs are
retained for 48 hours. An uncertain outcome holds remote dispensing until an
administrator verifies the dispenser and acknowledges the outcome.
