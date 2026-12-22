# Working in this repository

Home Assistant custom integration for **Budbee** parcel tracking.
Distributed via HACS; not part of HA core. One carrier in the
[ha-parcel-integrations](https://github.com/ha-parcel-integrations) suite,
**generated from ha-carrier-template** — everything outside *Carrier-specific
notes* is suite-wide; when in doubt check the template or a sibling repo.
No DTO layer.

## Shared conventions — fetch when relevant

Suite-wide rules live in
[`.github/CONVENTIONS.md`](https://github.com/ha-parcel-integrations/.github/blob/main/CONVENTIONS.md)
and are **not** repeated here. Don't fetch it every session — fetch it **before**
you act in one of these areas:

| Before you … | Fetch `CONVENTIONS.md` § |
|---|---|
| touch entities, sensors, config/options flow, coordinator, diagnostics, translations | *Home Assistant developer docs* (its table points on to the canonical HA page — don't rely on memory) |
| add/rename a parcel field, a `ParcelStatus`, or a bus event; change the sort/first-refresh; touch unmapped-status logging | *Parcel contract* — exact key set, units, sort, events + suppression; `test_parcels.py::test_normalize_publishes_exactly_the_canonical_keys` guards the key set |
| ship anything that rests on unconfirmed data | *Unconfirmed data* — one-shot WARNINGs for every guessed shape/code |
| consider "fixing" a lint/pattern the skill flags (poll interval, inline client, sync requests) | *Deliberate skill divergences* — likely intentional, don't re-flag |
| commit, bump, tag, release, or write release notes; add a feature without a test | *Workflow / Commits / Versioning / Testing* |

**Structure, options flow, dynamic polling and module layout are suite-wide**
and identical in every carrier — the authoritative spec is
[`ha-carrier-template/scaffold/CLAUDE.md`](https://github.com/ha-parcel-integrations/ha-carrier-template/blob/main/scaffold/CLAUDE.md).
This repo follows it exactly.

**Suite-wide tripwires, kept inline on purpose:**
- **First refresh in `__init__.py`, before `async_forward_entry_setups`** — from
  a forwarded platform HA can't catch `ConfigEntryNotReady` and half-sets-up the
  entry. Runtime-only; tests don't catch a regression.
- **Setup stale-entity sweep is scoped to `domain == "sensor"` and skips
  `non_parcel_unique_ids`** — else it deletes the refresh button / the
  summary+diagnostic sensors. Add a new non-parcel sensor's unique_id to the set.
- **Per-parcel sensors are removed by the summary sensor** via
  `entity_registry.async_remove` (self-removal races and leaves ghosts).

## Carrier-specific notes

**API mechanics live in `carrier-research/budbee/api/` (private research repo)** —
the two read routes, the envelope, both status vocabularies and the payload→
canonical mapping. Do not duplicate them here.

- **Two order types, two status maps, and that is the whole carrier.** A
  keyless `GET /v3/orders/{code}/meta` says `BOX` (locker) or `DELIVERY` (door);
  it picks the read route *and* the map. On the locker map Budbee's own
  `Delivered` means **in the box** → `at_pickup_point`, and `PickedUp` is the
  hand-over → `delivered`. Read the door map on a locker order and the
  integration announces a delivery while the parcel is still in a hatch. Never
  branch on `consignment.type`: that is *direction*, and it reads `DELIVERY` on
  locker orders too. `meta` is cached per code in the client (an order does not
  change type), so a steady poll is one request per parcel.
- **Two failure conventions.** The `/v3/*` routes report `ORDER_NOT_FOUND`
  inside an **HTTP 200** envelope; `/box/` answers a real **404**. `tracking/api.py`
  checks both, and either means "unknown code" → `None` → pending placeholder,
  never an error.
- **Two sources, two kinds of entry.** The setup menu offers an **account**
  (phone + SMS code, the Budbee app inbox) and a **tracking hub** (codes the
  user enters). Code lives in `tracking/` and `account/`; root `api.py`,
  `coordinator.py` and `parcels.py` are re-export shims for old import paths,
  guarded by `test_compat_imports.py`. **A missing `CONF_SOURCE` means
  `SOURCE_TRACKING`**: every entry from before the account source is a hub, and reading it the
  other way round turns each into an empty account. The manifest has no
  `single_config_entry`: the hub stays a singleton through the fixed unique id
  `budbee_tracking` (old hubs get it in the minor-version-2 migration), and
  accounts are one entry per `consumerId`.
- **The tracking hub has no credential, on purpose.** Budbee's tracking page
  asks for an e-mail as well; that only unmasks `consumer.*` /
  `consumerAddress.*` in the response — which is the HA user's own data and
  nothing a sensor reads. If `receiver` is ever wanted, it is an *optional*
  extra field, never a required one.
- **The account token never expires and is never refreshed.** It is stored
  with the phone number (for reauth) and nothing else from the login answer —
  no name, no e-mail. A bad token is **not** an error on the inbox routes: they
  answer an empty list. So the account coordinator calls `/consumers/me` before
  every inbox read and turns `FAILED` into `ConfigEntryAuthFailed`; drop that
  check and an expired login silently empties every sensor. The inbox routes
  also need the app's own headers (`APP_HEADERS` in `const.py`), or they answer
  `BAD_REQUEST`, which looks like an auth failure and is not one.
  `App-Locale` is Home Assistant's language and country (`sv-SE`), because
  Budbee writes the inbox texts and the SMS in it; a fixed `nl-NL` gave Swedish
  users Dutch badges. Which locales Budbee accepts is unknown, so an inbox
  `BAD_REQUEST` under any other locale retries once with `nl-NL` (the one seen
  working) and keeps it, with a one-shot WARNING.
- **The account reads every parcel through the tracking route.** The inbox
  only yields order tokens (`token`, the key the Budbee app reads, with
  `orderToken` as a fallback). An item's `type` is the delivery mode
  (`DELIVERY`/`BOX`), never a direction, and a finished order whose
  `cancelled` is `true` is skipped before any read (the real item carries it
  at the top level with `consignment: null`; the nested flag is a fallback);
  status and payload come from the same client and `normalize_parcel` as the
  hub, so both sources publish the same parcel for the same order. The inbox
  item rides along as `raw["account_order"]`, attached after normalising so it
  does not trip the unknown-field warning. Finished (`inactive`) orders are
  read once and cached in memory; one that does not read as delivered is left
  out with a WARNING rather than sitting among the incoming parcels for good.
  Every account parcel is incoming, and an account never stops polling.
- **The inbox item's key set is confirmed** (a Swedish door delivery,
  2026-12-17), so the first-item shape WARNING is retired. Still unseen: a
  cancelled item, an outgoing one and a finished one that was not delivered,
  so `account/parcels.py` warns once for an item without a token (keys only), once for
  anything that looks like a direction, and once per status of a finished
  order that is not delivered. `account/client.py` warns once with the HTTP
  status and `errorCode` of a rejected SMS code (that answer is unseen too).
- **`track_parcel` / `untrack_parcel` act on the tracking hub only** and raise
  the translated `tracking_hub_required` without one; `update_contents` works
  on every entry, with an optional `config_entry_id` when the code is ambiguous.
  The services go when the last loaded entry unloads.
- **`*****` is not a name.** The keyless read returns Budbee's mask literal for
  the recipient. `unmasked()` turns it into `None`; without it every parcel
  would report a receiver of `*****`.
- **Deliberate `None`s.** `weight` / `dimensions` (never exposed),
  `history` (**no** `events[]` on `/box/` and every history sub-route 404s
  there; the `DELIVERY` conspectus does carry `events[]`, confirmed on a
  Swedish door delivery 2026-12, but each is `{date, message, sender, icon}`:
  free text, partly written by the driver, and `icon` is a signed image URL
  that reads the same for different stages — nothing to map a status on, so
  they stay under `raw`) and `receiver` (masked, above). `latestPickupDate` is a
  *collection deadline*, not a delivery window, so it stays under `raw` rather
  than `planned_to`. Reflected in `const.py`'s `CAPABILITIES` (feeds the docs
  site's comparison table) — keep the two in agreement if that ever changes.
- **The locker `eta` is `planned_from`, ending at the end of that day.**
  `eta`/`etaInformation` are `null` until the parcel reaches a terminal
  (`ReturnedToTerminal`), confirmed live 2026-08-08 as the delivery-*into-the-
  locker* time (predicted 25 minutes ahead of the real drop) — not a
  door-delivery window, and not the collection deadline. It is a single
  moment, so `planned_window` stretches it to 23:59:59 in the order's own
  `timeZone` (Home Assistant's zone if that is missing). Like every pickup
  parcel it is emptied once the parcel is in the locker (`at_pickup_point`).
  The `shape:box-eta` one-shot WARNING still fires once, asking the user to
  confirm the value matched reality, since the confirmation so far is a single
  data point.
- **`pickup` is the order type.** `meta.type == BOX` is a structured route
  flag, so `pickup` is `True` for every locker order from the first poll and
  stays `True` after collection; a door delivery is `False`. `pickup_point` is
  the locker's name (never a street or city) and `None` when Budbee gives no
  name or the order is not a locker order. `sensor.en_route_to_pickup_point`
  counts active `pickup` parcels not yet `at_pickup_point` or `returning`, so a
  Box parcel counts from the first poll; `awaiting_pickup` counts
  `at_pickup_point`.
- **Door window uses the contract's shape table.** `consignment.start`/`stop`
  keep both ends; a start equal to the stop is one moment and ends at 23:59:59
  that day. Confirmed live (2026-12): `consignment` is `null` until Budbee plans
  the delivery, then fills in hours before the driver leaves.
- **Two door states lag; `_door_status` corrects them.** `NotStarted` stayed
  put for 18+ hours after Budbee had the parcel, so `NotStarted` with
  `orderLocation.parcelsPickedUpFromMerchant: true` is `in_transit`.
  `Collected` appeared only after the driver loaded the parcel for that day's
  round, so `Collected` on or after the `consignment.start` day is
  `out_for_delivery`; before it, or without a window, it stays `in_transit`
  (a shop collection on a route Budbee picks up itself). Both rest on one
  delivery; the bare map entries stay as they were. Door orders only — the
  locker map is untouched. `OnRouteDelivery` has not been seen live yet.
- **No `include_history` option** — the only carrier in the suite without one.
  A toggle that can never produce anything is worse than no toggle, and
  accumulating a timeline locally from polls was rejected: it would differ per
  user depending on when they installed the integration.
- **Outgoing is unverified.** The direction split reads `consignment.type ∈
  {RETURN, ON_DEMAND_PICKUP}` and the `CollectedShippingLabel` status; neither
  has been seen on a live shipment. The coordinator logs a one-shot WARNING the
  first time it classifies anything as outgoing, per the unconfirmed-data rule.
- **Door deliveries are confirmed** on one Swedish order (2026-12), from
  `NotStarted` to `Delivered`. `tracking/api.py` still warns (keys only — that
  payload carries an address and a door code) when the envelope has no
  `conspectus`, and an unknown `meta.type` warns and then tries both read
  routes rather than dropping the parcel.
- **Never surface `system`.** `meta.system` is an internal backend name and
  reads `INSTABOX` on a Dutch **Budbee** parcel. `brand` is the user-facing
  axis; the integration hard-codes `carrier: "Budbee"`.
- **Read-only, deliberately.** Budbee's API also exposes `PUT`/`POST` routes
  that change a real delivery (door codes, delivery windows, locker switching,
  ratings) and a STOMP feed. None of it is wired up, and none of it should be.
- **Unconfirmed-data reporting is the point, not an afterthought.** One real parcel
  built this integration — an NL locker order that had not moved. So every
  assumption beyond it logs a one-shot WARNING with a prefilled issue link:
  unmapped status (per order type), a payload field we do not know, an order
  type outside `BOX`/`DELIVERY`, a `meta` we could not route on, a sibling
  brand, an ETA on a locker order and the first outgoing shipment.
  `_warn_once()` in `tracking/api.py`, `tracking/parcels.py`,
  `account/client.py` and `account/parcels.py` backs all of it; `tests/conftest.py` clears the sets
  between tests.
  **Retired in 0.10.0:** the "first collected locker parcel" WARNING (did
  `deliveredAt` mean drop or collection?) — confirmed live 2026-08-08 as the
  collection timestamp, not the drop. **Retired 2026-12:** the full structure
  dump of every home delivery, once a real door order had been read end to end;
  a new top-level key still warns.
- **Access codes never reach `raw`.** `tracking/parcels.scrub()` drops
  `identification`, `identificationAtLocker`, `deliveryPinCode`,
  `entryAccessCode` and `doorCode` at any depth before `raw` is published, and
  the account source scrubs the inbox item the same way. Everything else stays
  in `raw`, the recipient's address and its coordinates included.
- **A downgrade leaves an account entry inert, not broken.** A release from
  before the account source loads it as an empty tracking hub and leaves its
  stored token and phone number alone; upgrading again restores it.
- **Redaction is stricter than elsewhere.** Besides the recipient, the payload
  carries locker coordinates and — on a door delivery — `identification.code`
  and `deliveryPinCode`. Those are physical access codes; a diagnostics file
  with one in it is a key posted in public. An account entry adds `jwt`,
  `phone`, `consumerId` and every `orderToken` / `token` in the inbox item.

## Running tests

```
python -m pytest tests/ --cov=custom_components.budbee
```

Coverage must stay **above 95%** (silver `test-coverage` rule). Run before
committing. A code change updates the README + this file + `docs/` in the same
commit; the API reference lives in the `api/` subfolder of this carrier's
directory under the private `carrier-research/budbee/`, never in this repo.
