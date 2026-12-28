# Hero Health for Home Assistant

<img src="assets/hero-dispenser-icon.svg" alt="Hero Health integration icon" width="100">

See your Hero medication dispenser's status, scheduled doses, and medication information in Home Assistant.

[![Latest release](https://img.shields.io/github/v/release/andrewtryder/ha-herohealth?style=flat-square)](https://github.com/andrewtryder/ha-herohealth/releases/latest)
[![Validation on main](https://img.shields.io/github/actions/workflow/status/andrewtryder/ha-herohealth/validate.yml?branch=main&style=flat-square&label=validation)](https://github.com/andrewtryder/ha-herohealth/actions/workflows/validate.yml)
[![HA compatibility on main](https://github.com/andrewtryder/ha-herohealth/actions/workflows/ha-smoketest.yml/badge.svg?branch=main&event=push)](https://github.com/andrewtryder/ha-herohealth/actions/workflows/ha-smoketest.yml)
[![License](https://img.shields.io/github/license/andrewtryder/ha-herohealth?style=flat-square)](LICENSE)
[![HACS custom integration](https://img.shields.io/badge/HACS-Custom-orange?style=flat-square)](https://my.home-assistant.io/redirect/hacs_repository/?owner=andrewtryder&repository=ha-herohealth&category=integration)

![Hero Health integration dashboard in Home Assistant](assets/hero-dashboard.jpg)

> [!WARNING]
> This integration can initiate a physical medication dispense through its safety-gated controls. Do not rely on an automation as a substitute for medical advice, checking the dispenser, or confirming the correct medication and dose. Review [Safety & Remote Dispensing](#safety--remote-dispensing) before using those controls.

## What can I do with it?

Monitor dispenser connectivity, upcoming and recent doses, missed doses, seven-day adherence, low-medication warnings, and information about medication slots. Use the sensors in dashboards or the [automation examples](docs/AUTOMATIONS.md). Safety-gated administrator actions can request scheduled and as-needed physical dispenses.

## Requirements and compatibility

- Home Assistant **2026.8.3 or newer**, HACS (or the built-in Home Assistant Marketplace in **2026.11+**), a Hero medication dispenser, and a Hero account.
- Powered by the [`herohealth`](https://github.com/andrewtryder/py-herohealth) Python SDK (`py-herohealth`), installed automatically by Home Assistant from PyPI via `manifest.json`.
- Some information depends on what Hero currently reports. When a live next-dose window has no future dose, the integration may use the recurring weekly schedule to show the next scheduled time.

## Install with HACS or Home Assistant Marketplace

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=andrewtryder&repository=ha-herohealth&category=integration)

1. Click the **Open your Home Assistant instance** button above (backwards compatible: opens **HACS** on earlier versions and the built-in **Home Assistant Marketplace** on **2026.11+**), or manually add `https://github.com/andrewtryder/ha-herohealth` as a custom repository in the **Integration** category.
2. Find and install **Hero Health**.
3. Restart Home Assistant.

## First-time setup

1. Go to **Settings → Devices & services → Add integration** and select **Hero Health**.
2. Sign in with your Hero account and finish setup.
3. Your dispenser and available entities appear in Home Assistant.

## What you'll see in Home Assistant

Available entities can include the next scheduled dose, doses taken and missed, recent dose activity, seven-day adherence, low-medication counts, individual medication slots, and dispenser connectivity. The dispense-availability sensor and scheduled-dose button are separate from monitoring entities. Entity availability depends on the dispenser and account data.

The **Vacation mode** binary sensor shows whether Hero reports that the
dispenser is currently in vacation mode. It is unavailable when Hero does not
provide that state.

## Common problems and troubleshooting

- If the dispenser appears unavailable or information is missing, check its connectivity and the Hero app, then review the integration in **Settings → Devices & services**.
- Some information may not be present in Hero's current data. Do not infer that a medication was taken solely from a missing or stale entity.
- For reproducible problems, open a [GitHub issue](https://github.com/andrewtryder/ha-herohealth/issues). Do not include credentials or private health information.

## Important limitations, safety, and privacy

## Safety & Remote Dispensing

The integration includes a safety-gated button entity (`button.hero_health_dispense_scheduled_dose`) and an administrative action (`hero_health.dispense_scheduled_dose`):

- **Strict Eligibility Window**: A dose can only be dispensed when Hero marks it ready (`time_to_take`) and the current time is starting 30 minutes before its scheduled time up to 6 hours after, matching Hero's physical dispenser rules.
- **Admin-Gated Execution**: Remote dispensing is restricted to Home Assistant administrators and always performs a fresh state check before dispensing.
- **Durable Idempotency Journal**: Dispenses are recorded in durable storage to prevent duplicate dispenses across restarts and reloads.
- **Fail-Closed Ambiguity Handling**: If communication drops after a dispense start frame has been sent, the dose state is flagged as unknown and subsequent remote dispenses for that time are blocked until dispenser state is physically verified.
- **Boundary Timers & Authoritative Refresh**: Availability sensors and buttons schedule local timers at window open/close boundaries and request a targeted Hero refresh at the scheduled dose time rather than relying on continuous cloud polling.

### As-needed dispensing

Enable as-needed dispensing for the medication in the Hero app. Home Assistant
creates a **Dispense 1 pill** button on the Hero device page for each loaded
medication with an ID and a positive as-needed allowance in Hero's inventory.
The button label shows the medication and slot. Verify the label before pressing
it. Pressing the button as an administrator requests one pill.

To enter a different quantity, find the medication's slot sensor in **Developer
Tools → States** and copy its `hero_pill_id` attribute into
`hero_health.dispense_as_needed` in **Developer Tools → Actions**. Select the Hero
connection, enter the quantity, and confirm the request.

Both controls use a fresh inventory snapshot and require Hero to approve the
medication and quantity in preflight. When a medication is removed or Hero
disables its as-needed allowance, its button becomes unavailable. Use the Hero
app or dispenser when the slot has no medication ID or Hero requires a dispense
passcode.

If Hero fails to confirm completion after the start request, Home Assistant holds
remote dispensing for that connection. Check the dispenser and verify the outcome
before running `hero_health.acknowledge_as_needed_dispense` with confirmation.
Acknowledgment clears the hold and retains the original request ID for duplicate
protection.

---

## Privacy & Database Storage

Home Assistant's recorder stores entity state changes over time. To protect sensitive medication information and keep your database performant:

- Detailed medication attributes (such as pill types, exact counts, medication IDs, and schedule details) are marked unrecorded (`_unrecorded_attributes`), excluding them from Recorder history attributes.
- Individual slot sensors (`sensor.hero_health_slot_<n>`) expose the current medication name (or "Empty") as their entity state for dashboard visibility. Home Assistant Recorder may store these state strings in database history and backups.
- As-needed button labels display medication names. Their generated entity IDs use the slot number, and the labels are excluded from Recorder history attributes.
- Users who wish to keep medication names out of database history entirely can disable individual slot sensor entities in Home Assistant, or exclude them from database history in `configuration.yaml` via Recorder settings:
  ```yaml
  recorder:
    exclude:
      entity_globs:
        - sensor.hero_health_slot_*
  ```
- Diagnostic downloads export only boolean and numeric operational metadata, omitting credentials, tokens, account identifiers, and private health data.

## More documentation

- [Automation examples](docs/AUTOMATIONS.md)
- [Migration from the earlier project](MIGRATION.md)
- [Contributing and development](CONTRIBUTING.md) and [porting notes](docs/porting-notes.md)

## Support and license

To remove the integration, go to **Settings → Devices & services → Hero Health**, open its menu, and select **Delete**. This removes local session stores, cached tokens, and entities.

If this integration is useful to you, you can support its development on [GitHub Sponsors](https://github.com/sponsors/andrewtryder) or [Ko-fi](https://ko-fi.com/andrewtryder).

This community project is independent and unofficial; it is not affiliated with or endorsed by Hero Health. Hero and Hero Health belong to their respective owner. See the [license](LICENSE).
