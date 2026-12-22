# Budbee Parcel Tracker

<!-- ha-marketplace:exclude-start -->
[![Release](https://img.shields.io/github/v/release/ha-parcel-integrations/ha-budbee.svg)](https://github.com/ha-parcel-integrations/ha-budbee/releases)
[![Downloads](https://img.shields.io/github/downloads/ha-parcel-integrations/ha-budbee/total.svg)](https://github.com/ha-parcel-integrations/ha-budbee/releases)
[![Marketplace](https://img.shields.io/badge/Marketplace-Default-41BDF5.svg)](https://hacs.xyz)
[![License](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
<!-- ha-marketplace:exclude-end -->

> 📦 Part of [**ha-parcel-integrations**](https://ha-parcel-integrations.github.io/), a family of package-tracking integrations for Home Assistant that all publish the same parcel format, statuses and events, so they plug into cross-carrier automations and the optional [Parcel Aggregator](https://github.com/ha-parcel-integrations/ha-parcel-aggregator). Browse the other carriers on the website.
>
> 💬 Questions or feedback? Join the discussion on the [Home Assistant community](https://community.home-assistant.io/t/packages-postnl-dhl-nl-dpd-and-gls-parcel-integration/112433/).

A custom Home Assistant integration that tracks your [Budbee](https://budbee.com) parcels — home deliveries and Budbee Box lockers, in the Netherlands, Belgium, Sweden, Denmark, Finland and Norway. Either sign in with the phone number of your Budbee app account and your parcels appear by themselves, or skip the account and enter each tracking or order number yourself.

## Contents

- [Features](#features)
- [Requirements](#requirements)
- [Installation](#installation)
- [Configuration](#configuration)
- [Options](#options)
- [Dynamic polling](#dynamic-polling)
- [Removal](#removal)
- [Sensors](#sensors)
- [Parcel status reference](#parcel-status-reference)
- [Events](#events)
- [Services](#services)
- [Examples](#examples)
- [Debugging](#debugging)
- [Troubleshooting](#troubleshooting)
- [Related integrations](#related-integrations)
- [Disclaimer](#disclaimer)
- [Contributing](#contributing)
- [License](#license)

## Features

- **Account**: sign in with your phone number and an SMS code, and the parcels in your Budbee app appear by themselves (new, see the note under [Configuration](#configuration))
- **Tracking codes**: track any number of Budbee parcels by tracking code — no account needed
- Per-parcel sensor with the canonical status (`registered` / `in_transit` / `out_for_delivery` / `delivered` / …), the carrier's own status text, the expected delivery window and a tracking deep-link
- Summary sensors: incoming parcels, next delivery, recently delivered parcels
- Read-only **Deliveries** calendar with the expected delivery windows
- `budbee.track_parcel` / `budbee.untrack_parcel` services, so a dashboard button can add a parcel to the tracking-code hub
- `budbee.update_contents` service (and a `contents` field on `track_parcel`) to note what is in a parcel; it titles the calendar event and shows on the next-delivery sensor
- Events + device triggers for no-code automations (parcel registered, status changed, delivered, delivery time changed)
- Parcels you *send* back through Budbee get their own summary sensors and events
- A parcel in a Budbee Box reports `at_pickup_point`, and only counts as delivered once you have actually collected it
- Manual refresh button and a diagnostic last-update sensor

## Requirements

- For the account: the phone number you use in the Budbee app, and that phone
  to receive the SMS code
- For tracking codes: a Budbee parcel and its tracking or order number, from
  the shipping confirmation or the tracking link the shop sent you — no
  account and no e-mail address needed

<!-- ha-marketplace:exclude-start -->
## Installation

### Marketplace (recommended)

1. Open the Marketplace and search for **Budbee**.
2. Install it.
3. Restart Home Assistant if it asks you to.

Or click the button below to open it directly in the Marketplace:

[![Open your Home Assistant instance and open a repository inside the Marketplace.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=ha-parcel-integrations&repository=ha-budbee&category=integration)

### Manual

Copy `custom_components/budbee` into your `config/custom_components/` folder and restart Home Assistant.
<!-- ha-marketplace:exclude-end -->

## Configuration

[![Open your Home Assistant instance and start setting up a new integration.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=budbee)

Or set it up by hand: add the integration via **Settings → Devices & Services → Add Integration → Budbee**, then choose how to follow your parcels.

### Account

Enter the phone number of your Budbee app account with its country code (`+31 6 …` or `0031 6 …`; a number starting with `06` is refused, because Budbee needs the country). Budbee texts you a code; enter it on the next screen. The integration then shows every parcel in your Budbee inbox: current orders are polled, finished ones are read once. Only the token Budbee hands out and the phone number (for signing in again) are stored. The entry is named *Budbee account*, with no part of your phone number in it or in the entity ids; each account you add gets its own entry, which you can rename.

Budbee's login does not expire on a schedule. If Budbee stops accepting it, Home Assistant asks you to sign in again with a new SMS code.

**The account source has not seen a real parcel yet.** It was built against an empty Budbee account, so the first parcel that shows up logs a warning listing the field names of the inbox order (no values) and asks you to report it. Every account parcel is shown as incoming. A finished order that Budbee does not report as delivered is left out and logged.

### Tracking codes

There is nothing to fill in: the hub is created immediately (Budbee tracking needs no account). There is one tracking-code hub per installation.

Then add parcels via the integration's **Configure** dialog, the [`budbee.track_parcel`](#services) service, or a [dashboard button](examples/dashboards/add_parcel_card.yaml). The tracking code is the order number in your shipping confirmation, or the last part of the `track.budbee.com/…` link the shop sent you.

Budbee's own tracking page also asks for the e-mail address the order was placed with. This integration does not: that second factor only unmasks your own name, address and phone number in the response, which the integration has no use for.

## Options

Open **Configure** on the integration entry:

| Section | Option | Default | Description |
|---|---|---|---|
| Parcels | Add / remove | — | Tracking-code hub only: manage the tracked tracking codes. Changes apply immediately, no restart. |
| Settings | Delivered parcels: filter by / amount | last 7 days | How long delivered parcels stay visible on the delivered sensor. |

There is no *parcel history* option here, unlike the other integrations in the family: Budbee's updates are free-text messages with no status attached, so every parcel's `history` attribute is `null`. On a home delivery the messages are still there, under `raw.events`.

## Dynamic polling

Instead of polling Budbee at the same rate around the clock, the integration
adjusts its own cadence to what your tracked parcels — sent and received —
are actually doing:

- **Quiet hours** — no polling between 00:00–06:00 local time, aside from one
  catch-up check at each end of that window (around midnight and around 6
  AM), so an overnight update is never missed.
- **Hot (every 15 minutes)** — while any tracked parcel is out for delivery
  today, starting an hour before its delivery window opens (or immediately if
  no window is known yet).
- **Normal (every 45 minutes)** — for anything else still on its way.
- **Fully paused** (tracking-code hub only) — once every tracked parcel has
  been delivered, or nothing is tracked at all, polling stops until you add a
  parcel back (adding one always triggers an immediate check, regardless of
  the pause). An account never pauses: a new order can appear in the inbox at
  any time, so it keeps the normal cadence.
- A small, fixed per-hub offset is added on top, so not every Budbee hub out
  there polls at exactly the same second.

## Removal

Standard HA removal applies: **Settings → Devices & Services → Budbee → ⋮ → Delete**. The tracking-code hub stores nothing on Budbee's side; an account entry only signed in, the same way the Budbee app does.

## Sensors

| Entity | Description |
|---|---|
| `sensor.budbee_incoming_parcels` | Number of active tracked parcels, full list under the `parcels` attribute |
| `sensor.budbee_parcel_<code>` | One per tracked parcel; state is the canonical status, attributes carry the full normalised parcel |
| `sensor.budbee_next_delivery` | Earliest expected delivery moment across all active parcels |
| `sensor.budbee_en_route_to_pickup_point` | Incoming parcels headed for a Budbee Box that have not arrived yet |
| `sensor.budbee_awaiting_pickup` | Incoming parcels that are ready to collect at a pickup point |
| `sensor.budbee_delivered_parcels` | Recently delivered parcels (see the retention option) |
| `sensor.budbee_outgoing_parcels` | Parcels you are sending back through Budbee |
| `sensor.budbee_delivered_outgoing_parcels` | Recently completed outgoing parcels |
| `sensor.budbee_last_successful_update` | Diagnostic: when Budbee was last polled successfully |

The names above are the tracking-code hub's. An account's entities carry its entry name, for example `sensor.budbee_1234_incoming_parcels`.

A delivered parcel moves from its per-parcel sensor to the delivered sensor automatically.

A **`calendar.budbee_deliveries`** entity shows expected delivery dates for
active parcels — read-only, no extra API calls.

A **`button.budbee_refresh`** entity forces an immediate poll, without waiting
for the next scheduled interval.

## Parcel status reference

The `status` field is the carrier-agnostic enum shared by the whole integration family:

| Status | Meaning |
|---|---|
| `registered` | Booked with Budbee, not collected from the shop yet |
| `in_transit` | Collected, in the network |
| `out_for_delivery` | With the courier today (home deliveries only) |
| `at_pickup_point` | Waiting for you in the Budbee Box |
| `delivered` | Handed over — for a locker parcel, collected by you |
| `returning` | On its way back to the shop |
| `problem` | A delivery attempt failed, or the parcel was not collected in time |
| `unknown` | Budbee does not know this code yet, or reported a status we have not mapped |

Budbee's own status is always available as `raw_status`.

**Budbee Box parcels are the reason this matters.** Budbee reports `Delivered`
the moment a parcel goes *into* the locker, which is not the same as you having
it. This integration maps that to `at_pickup_point`; `delivered` only fires once
Budbee reports `PickedUp`.

## Events

The integration fires these on the event bus (also available as device triggers on the Budbee device):

| Event | When |
|---|---|
| `budbee_parcel_registered` | A new parcel appears in the active list |
| `budbee_parcel_status_changed` | A parcel's canonical status changes (`old_status` / `new_status` in the payload), except the final hop to delivered |
| `budbee_parcel_delivered` | A parcel is delivered |
| `budbee_parcel_delivery_time_changed` | The expected delivery window changes |
| `budbee_outgoing_parcel_status_changed` | A parcel you are sending changes status |
| `budbee_outgoing_parcel_delivered` | A parcel you sent reached its destination |

Every payload is the full normalised parcel plus the hub's `device_id`. Events are suppressed on the first refresh after start-up.

## Services

| Service | Fields | Description |
|---|---|---|
| `budbee.track_parcel` | `tracking_code`, `contents` (optional) | Start tracking a parcel on the tracking-code hub |
| `budbee.untrack_parcel` | `tracking_code` | Stop tracking a parcel on the tracking-code hub |
| `budbee.update_contents` | `tracking_code`, `contents`, `config_entry_id` (optional) | Set, replace or clear (empty text) a note on what is in a parcel, on the hub or an account |

`track_parcel` and `untrack_parcel` need the tracking-code hub; an account's parcels come from the Budbee app. With more than one entry, `update_contents` stores the note on every entry that lists the code, and asks for `config_entry_id` when none does.

The `contents` text is stored locally, never sent to Budbee, and fills the parcel's `contents` field; it titles the parcel's calendar event and shows on the next-delivery sensor.

## Examples

Ready-to-paste automations and dashboard snippets live in [`examples/`](examples/), including tracking a new parcel straight from a dashboard.

### Community Lovelace cards

Third-party cards that work with this integration's sensors:

- [jonisnet/ha-parcel-card](https://github.com/jonisnet/ha-parcel-card)
- [klaptafel/ha-package-tracker-card](https://github.com/klaptafel/ha-package-tracker-card)

## Debugging

```yaml
logger:
  logs:
    custom_components.budbee: debug
```

## Troubleshooting

- **A parcel shows `unknown`** — Budbee does not know the number yet (their API answers `ORDER_NOT_FOUND` until the shop hands the parcel over), or the number is wrong. It picks up automatically once Budbee registers it.
- **No expected delivery time on a locker parcel until it reaches a terminal** — a Budbee Box order only gets an ETA once it's on its final leg to the locker; before that, `planned_from` is empty. The ETA runs to the end of that day and clears once the parcel is in the locker. It never gets a *collection* deadline either — that's a different date (when you must pick it up) and stays under the raw attribute, not the delivery window.
- **No status history** — a locker parcel has no event list at all, and a home delivery's updates are free-text messages without a status, so the `history` attribute is always empty. A home delivery's messages are under `raw.events`.
- **A status logs "Unrecognised Budbee status"** — please [open an issue](https://github.com/ha-parcel-integrations/ha-budbee/issues/new?template=unrecognised_status.yml) with the logged line so the mapping can be extended.

## Related integrations

This integration is part of [**ha-parcel-integrations**](https://ha-parcel-integrations.github.io/) — a family of
parcel-carrier integrations that all publish the same canonical parcel format,
statuses and events.

- [**Parcel Aggregator**](https://github.com/ha-parcel-integrations/ha-parcel-aggregator) rolls every installed carrier
  up into one set of sensors.
- Browse [the organisation](https://ha-parcel-integrations.github.io/) for the current list of supported carriers.

## Disclaimer

This is an independent, community-built project. It is not affiliated with, endorsed by, sponsored by, or supported by Budbee, Home Assistant, or any other third party referenced in this project. Please don't contact Budbee for support with this integration.

All third-party trademarks, trade names, product names, logos, and other brand assets are the property of their respective owners. References to them are solely to identify the relevant carrier or service and do not imply affiliation, sponsorship, or endorsement. Nothing in this project grants or implies any licence or right to use third-party brand assets.

This integration may rely on public, unofficial, or undocumented carrier interfaces, accessed with your own account or API key where required. These may change or be withdrawn without notice and may be subject to Budbee's terms. Data is sent only to Budbee's own services or those of its group; this project operates no servers of its own. You are responsible for ensuring that your use complies with applicable law and those terms. Use is at your own risk; see the [licence](LICENSE) for warranty limitations.

The tracking-code hub uses the same public tracking endpoint as Budbee's own consumer tracking page; the account uses the routes of Budbee's own app. Both only read. Be gentle with the polling interval.

## Contributing

Pull requests and issues are welcome. Please open an issue before
submitting a large change.

## License

[MIT](LICENSE)
