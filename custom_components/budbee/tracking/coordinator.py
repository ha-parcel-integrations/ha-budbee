"""Coordinator for the Budbee tracking-code source.

Fetching and event firing only — the parcel mapping lives in :mod:`.parcels`.
The account source subclasses this coordinator and replaces only the fetch, so
both sources publish, split and announce parcels the same way.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import hashlib
import logging

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from ..const import (
    CONF_PARCELS,
    CONF_TRACKING_CODE,
    DOMAIN,
    HOT_INTERVAL_MINUTES,
    HOT_LOOKAHEAD_HOURS,
    MID_INTERVAL_MINUTES,
    NEW_ISSUE_URL,
    QUIET_WINDOW_END_HOUR,
    QUIET_WINDOW_START_HOUR,
    STAGGER_MINUTES,
    ParcelStatus,
)
from ..contents import ContentsStore, normalize_code
from .api import BudbeeApiClient, BudbeeApiError
from .parcels import (
    apply_delivered_filter,
    is_outgoing,
    normalize_parcel,
    sort_parcels_by_ts,
    zone_name,
)

_LOGGER = logging.getLogger(__name__)


def _stagger_minutes(entry_id: str) -> int:
    """Deterministic per-install offset, stable across restarts."""
    digest = hashlib.sha256(entry_id.encode()).hexdigest()
    return int(digest, 16) % STAGGER_MINUTES


def _in_quiet_window(moment: datetime) -> bool:
    """Whether ``moment`` (local time) falls in the no-polling window."""
    return QUIET_WINDOW_START_HOUR <= moment.hour < QUIET_WINDOW_END_HOUR


def _next_anchor(now: datetime) -> datetime:
    """Return the next of the two daily anchors (00:00 / 06:00 local)."""
    six_today = now.replace(
        hour=QUIET_WINDOW_END_HOUR, minute=0, second=0, microsecond=0
    )
    if now < six_today:
        return six_today
    return (now + timedelta(days=1)).replace(
        hour=QUIET_WINDOW_START_HOUR, minute=0, second=0, microsecond=0
    )


def _hottest_tier_minutes(active_parcels: list[dict], now: datetime) -> int | None:
    """Tier for the barcode-based model (Section 2.1).

    ``None`` means "stop polling entirely" — nothing is tracked, or every
    tracked parcel (incoming and outgoing) is already delivered (already
    filtered out of ``active_parcels`` by the caller).
    """
    if not active_parcels:
        return None

    for parcel in active_parcels:
        if parcel["status"] != ParcelStatus.OUT_FOR_DELIVERY:
            continue
        planned_from = parcel.get("planned_from")
        if not planned_from:
            return HOT_INTERVAL_MINUTES
        planned_dt = dt_util.parse_datetime(planned_from)
        if planned_dt is None:
            return HOT_INTERVAL_MINUTES
        if dt_util.as_utc(now) >= dt_util.as_utc(planned_dt) - timedelta(
            hours=HOT_LOOKAHEAD_HOURS
        ):
            return HOT_INTERVAL_MINUTES

    return MID_INTERVAL_MINUTES


# Home Assistant floors the loop time when it schedules a refresh, so a poll
# aimed exactly at an anchor can fire up to a second early, land just outside
# the quiet window and reschedule itself for the same anchor in a tight loop.
_ANCHOR_SLACK = timedelta(seconds=2)


def _next_update_interval(
    now: datetime, tier_minutes: int | None, entry_id: str
) -> timedelta | None:
    """Turn a tier into the coordinator's next ``update_interval``.

    ``None`` fully suspends scheduling (``DataUpdateCoordinator`` honours
    this natively). Otherwise, clamp the naive next-due time forward to the
    next anchor whenever it would land inside the quiet window — including
    when ``now`` itself is already inside it (an anchor poll computing its
    own follow-up).
    """
    if tier_minutes is None:
        return None

    if _in_quiet_window(now):
        return _next_anchor(now) - now + _ANCHOR_SLACK

    stagger = timedelta(minutes=_stagger_minutes(entry_id))
    candidate = now + timedelta(minutes=tier_minutes) + stagger
    if _in_quiet_window(candidate):
        return _next_anchor(now) - now + _ANCHOR_SLACK
    return candidate - now


class BudbeeCoordinator(DataUpdateCoordinator[list[dict]]):
    """Polls each tracked parcel and publishes the canonical parcel lists.

    The tracked parcels are the tracking codes the user entered (stored in the
    entry options). Each is
    fetched individually and merged into one list; ``coordinator.data`` is the
    active incoming parcels, ``self.delivered`` the collected ones, and
    ``self.outgoing`` / ``self.delivered_outgoing`` the same split for parcels
    the user is *sending* (a return or an on-demand pickup).
    """

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        client: BudbeeApiClient,
        entry: ConfigEntry,
    ) -> None:
        """Initialise the coordinator."""
        super().__init__(
            hass,
            _LOGGER,
            # Passing config_entry makes self.config_entry available on the
            # base class, which every helper below relies on.
            config_entry=entry,
            name=DOMAIN,
            # Recomputed at the end of every refresh — start with the hot
            # cadence so the very first poll, right after setup, happens
            # promptly regardless of what it finds.
            update_interval=timedelta(minutes=HOT_INTERVAL_MINUTES),
        )
        self._client = client
        self.contents_store = ContentsStore(hass, entry.entry_id)
        self.delivered: list[dict] = []
        self.outgoing: list[dict] = []
        self.delivered_outgoing: list[dict] = []
        # tracking_code -> last successful raw payload, so a transient fetch
        # failure or a not-found blip keeps the parcel visible instead of
        # dropping its sensor. Lives for the integration's lifetime (resets on
        # restart).
        self._raw_cache: dict[str, dict] = {}
        # Tracking codes confirmed delivered on a prior refresh (either
        # direction — a delivered *or* collected parcel's payload can never
        # change again) — excluded from the fetch this cycle. Keyed on the
        # code the request was made with, not the barcode. Lives for the
        # integration's lifetime (resets on restart).
        self._delivered_codes: set[str] = set()
        # Codes whose last fetch failed: the first failure warns, repeats log
        # at DEBUG and a recovery once at INFO, so a parcel that stays
        # unreachable for days does not flood the log.
        self._failing_codes: set[str] = set()
        # barcode -> last seen ParcelStatus, per direction, and the last seen
        # (planned_from, planned_to). ``None`` on the first refresh so events
        # are suppressed for parcels that already existed when the integration
        # started — otherwise every restart would flood users with
        # "registered" notifications.
        self._known_state: dict[str, ParcelStatus] | None = None
        self._known_outgoing_state: dict[str, ParcelStatus] | None = None
        self._known_delivery_times: dict[str, tuple[str | None, str | None]] | None = (
            None
        )
        # Cached device id, attached to every fired event so device-trigger
        # automations can filter to this device.
        self._cached_device_id: str | None = None
        # Timestamp of the last successful poll (diagnostic sensor).
        self.last_success_time: datetime | None = None
        # Outgoing shipments are mapped from signals no live parcel has shown
        # us yet, so the first one to appear is worth a report.
        self._outgoing_reported = False
        # Last tier computed by _hottest_tier_minutes — surfaced in
        # diagnostics; ``None`` before the first refresh and whenever polling
        # is fully suspended (nothing tracked, or everything delivered).
        self._current_tier_minutes: int | None = None
        # id(parcel) -> the code the user entered, which keys the contents store
        # and can differ from the parcel's own barcode (or be all there is when
        # the barcode is missing).
        self._parcel_codes: dict[int, str] = {}

    def _note_failure(self, key: str, label: str, error: BaseException) -> None:
        """Warn the first time ``key`` fails, then only at DEBUG."""
        if key in self._failing_codes:
            _LOGGER.debug("Budbee fetch still failing for %s: %s", label, error)
            return
        self._failing_codes.add(key)
        _LOGGER.warning("Budbee fetch failed for %s: %s", label, error)

    def _note_recovery(self, key: str, label: str) -> None:
        """Log once at INFO when a failing ``key`` answers again."""
        if key in self._failing_codes:
            self._failing_codes.discard(key)
            _LOGGER.info("Budbee fetch for %s recovered", label)

    def _apply_contents(self, parcel: dict, code: object) -> dict:
        """Put the user's own contents text over the carrier's, when there is one."""
        user_value = self.contents_store.get(code)
        if user_value is not None:
            parcel["contents"] = user_value
        return parcel

    @callback
    def async_reapply_contents(self) -> None:
        """Show a changed contents value without polling the carrier again.

        Publishes new dicts: Home Assistant's current states hold the old ones,
        so changing those in place would look like no change at all.
        """
        # Old ids stay: known_codes also lists parcels the delivered filter hides.
        codes = dict(self._parcel_codes)

        def reapplied(parcels: list[dict]) -> list[dict]:
            fresh = []
            for parcel in parcels:
                code = self._parcel_codes.get(id(parcel), parcel.get("barcode") or "")
                copy = self._apply_contents({**parcel, "contents": None}, code)
                codes[id(copy)] = code
                fresh.append(copy)
            return fresh

        self.data = reapplied(self.data or [])
        self.delivered = reapplied(self.delivered)
        self.outgoing = reapplied(self.outgoing)
        self.delivered_outgoing = reapplied(self.delivered_outgoing)
        self._parcel_codes = codes
        self.async_update_listeners()

    @property
    def current_tier_minutes(self) -> int | None:
        """Tier minutes computed on the last refresh (diagnostics only)."""
        return self._current_tier_minutes

    @property
    def delivered_codes(self) -> set[str]:
        """Tracking codes currently skipped from the fetch (diagnostics only)."""
        return self._delivered_codes

    @property
    def known_codes(self) -> set[str]:
        """Every code this entry publishes, so a service can find its entry."""
        return {normalize_code(code) for code in self._parcel_codes.values()}

    def _device_id(self) -> str | None:
        """Resolve (and cache) this entry's device id for event payloads."""
        if self._cached_device_id is not None:
            return self._cached_device_id
        registry = dr.async_get(self.hass)
        device = next(
            iter(
                dr.async_entries_for_config_entry(registry, self.config_entry.entry_id)
            ),
            None,
        )
        if device is not None:
            self._cached_device_id = device.id
        return self._cached_device_id

    def _tracked(self) -> list[str]:
        """Return the configured tracking codes."""
        return [
            item[CONF_TRACKING_CODE]
            for item in self.config_entry.options.get(CONF_PARCELS, [])
            if item.get(CONF_TRACKING_CODE)
        ]

    async def _async_update_data(self) -> list[dict]:
        try:
            return await self._async_poll()
        except Exception:
            # The base class keeps the last interval after a failure, which
            # after an overnight poll is the whole quiet window.
            now = dt_util.now()
            tier = self._tier((self.data or []) + self.outgoing, now)
            self.update_interval = _next_update_interval(
                now,
                tier if tier is not None else MID_INTERVAL_MINUTES,
                self.config_entry.entry_id,
            )
            raise

    async def _async_poll(self) -> list[dict]:
        """Fetch every tracked parcel and split by direction and delivery."""
        codes = self._tracked()

        # Drop cache entries for parcels the user no longer follows, so the
        # cache stays bounded — and let the client forget their routing too, so
        # a re-added code is routed afresh.
        tracked_codes = set(codes)
        for code in list(self._raw_cache):
            if code not in tracked_codes:
                del self._raw_cache[code]
                self._client.forget(code)
        self._delivered_codes &= tracked_codes
        self._failing_codes &= tracked_codes

        # A delivered (or collected) parcel's payload can never change again,
        # so it is dropped from the fetch — not from ``codes``/the options
        # list, which stays untouched until the user removes it by hand.
        codes_to_fetch = [code for code in codes if code not in self._delivered_codes]

        results = await asyncio.gather(
            *(self._client.async_get_parcel(code) for code in codes_to_fetch),
            return_exceptions=True,
        )

        raws_by_code: dict[str, dict] = {}
        errors = 0
        for code, result in zip(codes_to_fetch, results, strict=True):
            if isinstance(result, BaseException):
                if not isinstance(result, (BudbeeApiError, aiohttp.ClientError)):
                    raise result
                errors += 1
                self._note_failure(code, code, result)
                cached = self._raw_cache.get(code)
                if cached is not None:
                    raws_by_code[code] = cached
                continue

            self._note_recovery(code, code)

            if result is None:
                # Unknown code, or not handed to Budbee yet. Keep prior data if
                # we have it, otherwise show a pending placeholder so the user
                # still sees the parcel they asked us to track.
                raws_by_code[code] = self._raw_cache.get(code) or {"token": code}
                continue

            # The response's own token can be missing on edge payloads; fall
            # back to the code we asked for so the sensor keeps its key.
            result.setdefault("token", code)
            self._raw_cache[code] = result
            raws_by_code[code] = result

        # Codes skipped from the fetch above (already confirmed delivered) —
        # re-add their cached payload so the delivered sensor keeps its data
        # until the retention filter drops it.
        for code in self._delivered_codes:
            cached = self._raw_cache.get(code)
            if cached is not None:
                raws_by_code[code] = cached

        if codes_to_fetch and errors == len(codes_to_fetch) and not raws_by_code:
            raise UpdateFailed("Budbee unreachable for all tracked parcels")

        entries = await self._async_normalize(raws_by_code)
        # Rebuilt fresh from this cycle's data — a code whose payload just
        # flipped to delivered is skipped starting next cycle; one that
        # somehow un-delivers (should not happen, but the fetch list must
        # never permanently drop a code) rejoins it automatically.
        self._delivered_codes = {
            code for code, _, parcel in entries if parcel["delivered"]
        }
        # Only stamp the diagnostic timestamp when at least one fetch actually
        # succeeded (or nothing needed fetching) — a poll served entirely from
        # cache must not present itself as a successful update.
        return self._publish(
            entries, succeeded=not codes_to_fetch or errors < len(codes_to_fetch)
        )

    async def _async_normalize(
        self, raws_by_code: dict[str, dict]
    ) -> list[tuple[str, dict, dict]]:
        """Normalise every payload and overlay the user's contents text."""
        zones = {
            name: await dt_util.async_get_time_zone(name)
            for raw in raws_by_code.values()
            if (name := zone_name(raw)) is not None
        }
        return [
            (code, raw, self._apply_contents(normalize_parcel(raw, zones=zones), code))
            for code, raw in raws_by_code.items()
        ]

    def _is_outgoing(self, raw: dict) -> bool:
        """Whether a payload is a shipment the user is sending."""
        return is_outgoing(raw)

    def _tier(self, active_parcels: list[dict], now: datetime) -> int | None:
        """Polling tier for the active parcels; ``None`` stops polling."""
        return _hottest_tier_minutes(active_parcels, now)

    def _publish(
        self, entries: list[tuple[str, dict, dict]], *, succeeded: bool
    ) -> list[dict]:
        """Split, filter and announce this cycle's parcels; return the active ones."""
        self._parcel_codes = {id(parcel): code for code, _, parcel in entries}
        incoming = [parcel for _, raw, parcel in entries if not self._is_outgoing(raw)]
        outgoing = [parcel for _, raw, parcel in entries if self._is_outgoing(raw)]
        if outgoing:
            self._report_outgoing()

        delivered_in, active_in = self._split_delivered(incoming)
        delivered_out, self.outgoing = self._split_delivered(outgoing)
        self.delivered = apply_delivered_filter(delivered_in, self.config_entry)
        self.delivered_outgoing = apply_delivered_filter(
            delivered_out, self.config_entry
        )

        # Events and remembered state cover every parcel; the retention option
        # only limits what the delivered sensor shows.
        combined_in = active_in + delivered_in
        combined_out = self.outgoing + delivered_out
        self._fire_change_events(combined_in)
        self._fire_outgoing_change_events(combined_out)
        self._known_state = self._status_map(combined_in)
        self._known_outgoing_state = self._status_map(combined_out)
        self._known_delivery_times = {
            parcel["barcode"]: (parcel.get("planned_from"), parcel.get("planned_to"))
            for parcel in combined_in
            if parcel.get("barcode")
        }

        if succeeded:
            self.last_success_time = datetime.now(UTC)

        now = dt_util.now()
        # Hottest status across both directions: a parcel the user is sending
        # out for delivery is just as "happening in the next hour" as one
        # arriving.
        tracked_active = active_in + self.outgoing
        self._current_tier_minutes = self._tier(tracked_active, now)
        self.update_interval = _next_update_interval(
            now, self._current_tier_minutes, self.config_entry.entry_id
        )

        return active_in

    def _split_delivered(self, parcels: list[dict]) -> tuple[list[dict], list[dict]]:
        """Return (delivered, active), both sorted."""
        delivered = sort_parcels_by_ts(
            [p for p in parcels if p["delivered"]], "delivered_at", descending=True
        )
        active = sort_parcels_by_ts(
            [p for p in parcels if not p["delivered"]], "planned_from"
        )
        return delivered, active

    @staticmethod
    def _status_map(parcels: list[dict]) -> dict[str, ParcelStatus]:
        """Map barcode -> status, for the next poll's change detection."""
        return {p["barcode"]: p["status"] for p in parcels if p.get("barcode")}

    def _report_outgoing(self) -> None:
        """Ask for a report the first time an outgoing shipment is recognised.

        The direction split reads ``consignment.type`` and the
        ``CollectedShippingLabel`` status, neither of which has been seen on a
        live Budbee shipment. One WARNING per HA session, keys only — the
        payload carries an address.
        """
        if self._outgoing_reported:
            return
        self._outgoing_reported = True
        _LOGGER.warning(
            "Budbee reported a parcel as outgoing (one you are sending) for "
            "the first time. That split has never been checked against a real "
            "return shipment, so please tell us whether it got it right — "
            "either way. If the parcel is one you are *receiving*, it is now "
            "on the wrong sensor and we want to know."
            "\n  Please report it: %s",
            NEW_ISSUE_URL,
        )

    def _fire_change_events(self, parcels: list[dict]) -> None:
        """Fire registered / status-changed / delivered / delivery-time events.

        Silent on the very first refresh — we cannot know which parcels are
        genuinely new versus already present before HA started.

        The event contract, identical across the suite:

        * every payload is the full normalised parcel plus ``device_id``;
        * the hop **to** ``delivered`` fires only ``_parcel_delivered``, never
          also ``_parcel_status_changed``;
        * a barcode first seen already-delivered fires nothing;
        * ``registered`` only fires for a new, not-yet-delivered barcode;
        * an ETA going ``value → null`` is intentionally silent — the carrier
          just lost the window, which is not worth waking someone up for.

        On a locker order ``delivered`` is ``PickedUp``, not Budbee's own
        ``Delivered`` — that one means the parcel reached the locker, and fires
        a status change to ``at_pickup_point`` instead.
        """
        if self._known_state is None:
            return

        known_times = self._known_delivery_times or {}
        device_id = self._device_id()

        for parcel in parcels:
            barcode = parcel.get("barcode")
            if not barcode:
                continue
            new_status = parcel["status"]
            if barcode not in self._known_state:
                if new_status != ParcelStatus.DELIVERED:
                    self.hass.bus.async_fire(
                        f"{DOMAIN}_parcel_registered",
                        {**parcel, "device_id": device_id},
                    )
                continue

            if self._known_state[barcode] != new_status:
                if new_status == ParcelStatus.DELIVERED:
                    self.hass.bus.async_fire(
                        f"{DOMAIN}_parcel_delivered",
                        {**parcel, "device_id": device_id},
                    )
                else:
                    self.hass.bus.async_fire(
                        f"{DOMAIN}_parcel_status_changed",
                        {
                            **parcel,
                            "device_id": device_id,
                            "old_status": self._known_state[barcode],
                            "new_status": new_status,
                        },
                    )

            old_from, old_to = known_times.get(barcode, (None, None))
            new_from = parcel.get("planned_from")
            new_to = parcel.get("planned_to")
            from_changed = new_from is not None and new_from != old_from
            to_changed = new_to is not None and new_to != old_to
            if from_changed or to_changed:
                self.hass.bus.async_fire(
                    f"{DOMAIN}_parcel_delivery_time_changed",
                    {
                        **parcel,
                        "device_id": device_id,
                        "old_planned_from": old_from,
                        "new_planned_from": new_from,
                        "old_planned_to": old_to,
                        "new_planned_to": new_to,
                    },
                )

    def _fire_outgoing_change_events(self, parcels: list[dict]) -> None:
        """Fire outgoing status-changed / delivered events.

        No ``registered`` and no delivery-time event for outgoing (deliberate,
        same as the rest of the suite). The hop to ``delivered`` fires only
        ``_outgoing_parcel_delivered``.
        """
        if self._known_outgoing_state is None:
            return
        device_id = self._device_id()
        for parcel in parcels:
            barcode = parcel.get("barcode")
            if not barcode or barcode not in self._known_outgoing_state:
                continue
            new_status = parcel["status"]
            if self._known_outgoing_state[barcode] == new_status:
                continue
            if new_status == ParcelStatus.DELIVERED:
                self.hass.bus.async_fire(
                    f"{DOMAIN}_outgoing_parcel_delivered",
                    {**parcel, "device_id": device_id},
                )
            else:
                self.hass.bus.async_fire(
                    f"{DOMAIN}_outgoing_parcel_status_changed",
                    {
                        **parcel,
                        "device_id": device_id,
                        "old_status": self._known_outgoing_state[barcode],
                        "new_status": new_status,
                    },
                )
