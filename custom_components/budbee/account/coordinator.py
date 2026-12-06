"""Coordinator for the Budbee account source.

The inbox only says which orders the account has. Each order is then read
through the tracking route and normalised there, and the tracking coordinator's
publishing (contents, delivered split, events, polling tier) is reused as is.
"""

from __future__ import annotations

import asyncio
from datetime import datetime
import logging
from typing import Any

import aiohttp
from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed

from ..const import MID_INTERVAL_MINUTES
from ..tracking.api import BudbeeApiClient, BudbeeApiError
from ..tracking.coordinator import BudbeeCoordinator
from ..tracking.parcels import is_outgoing, scrub
from .client import BudbeeAccountClient, BudbeeAuthError
from .parcels import (
    is_cancelled,
    order_token,
    report_direction,
    report_inactive_not_delivered,
    report_item_shape,
)

_LOGGER = logging.getLogger(__name__)

# A first poll reads every past order once; keep that burst polite.
MAX_PARALLEL_READS = 4


class BudbeeAccountCoordinator(BudbeeCoordinator):
    """Publishes the parcels in one Budbee account's inbox."""

    def __init__(
        self,
        hass: HomeAssistant,
        account: BudbeeAccountClient,
        client: BudbeeApiClient,
        entry: ConfigEntry,
    ) -> None:
        """Initialise the coordinator."""
        super().__init__(hass, client, entry)
        self._account = account
        # token -> the record read once for a finished order. A finished order
        # cannot change, so it is never read again while it stays in the inbox.
        self._inactive: dict[str, dict] = {}
        self._reads = asyncio.Semaphore(MAX_PARALLEL_READS)

    @property
    def delivered_codes(self) -> set[str]:
        """Finished orders that are no longer read (diagnostics only)."""
        return set(self._inactive)

    def _is_outgoing(self, raw: dict) -> bool:
        """Every account parcel is one the user receives."""
        return False

    def _tier(self, active_parcels: list[dict], now: datetime) -> int | None:
        """Never stop: a new order can appear in the inbox at any time."""
        tier = super()._tier(active_parcels, now)
        return MID_INTERVAL_MINUTES if tier is None else tier

    async def _async_read(self, token: str) -> dict[str, Any] | None:
        async with self._reads:
            return await self._client.async_get_parcel(token)

    async def _async_poll(self) -> list[dict]:
        """Read the inbox, then each order through the tracking route."""
        try:
            # The inbox answers a rejected token with an empty list, so the
            # token is checked first; otherwise an expired login would quietly
            # empty every sensor.
            await self._account.async_check()
            active, inactive = await self._account.async_orders()
        except BudbeeAuthError as err:
            raise ConfigEntryAuthFailed("Budbee no longer accepts this login") from err
        except (BudbeeApiError, aiohttp.ClientError) as err:
            raise UpdateFailed(f"Budbee account unreachable: {err}") from err

        if active or inactive:
            report_item_shape(next(iter([*active, *inactive])))

        items: dict[str, Any] = {}
        active_tokens: list[str] = []
        inactive_tokens: list[str] = []
        for source, tokens in ((active, active_tokens), (inactive, inactive_tokens)):
            for item in source:
                # A cancelled order never reaches the user; leaving it out here
                # keeps every cancellation in the archive from logging a warning.
                if source is inactive and is_cancelled(item):
                    continue
                token = order_token(item)
                if token is None or token in items:
                    continue
                items[token] = item
                tokens.append(token)

        self._failing_codes &= set(items)
        for token in list(self._raw_cache):
            if token not in items:
                del self._raw_cache[token]
                self._client.forget(token)
        finished = set(inactive_tokens)
        self._inactive = {
            token: record
            for token, record in self._inactive.items()
            if token in finished
        }

        to_read = active_tokens + [
            t for t in inactive_tokens if t not in self._inactive
        ]
        results = await asyncio.gather(
            *(self._async_read(token) for token in to_read), return_exceptions=True
        )

        raws_by_code: dict[str, dict] = {}
        errors = 0
        for token, result in zip(to_read, results, strict=True):
            if isinstance(result, BaseException):
                if not isinstance(result, (BudbeeApiError, aiohttp.ClientError)):
                    raise result
                errors += 1
                self._note_failure(token, "an inbox order", result)
                if (cached := self._raw_cache.get(token)) is not None:
                    raws_by_code[token] = cached
                continue
            self._note_recovery(token, "an inbox order")
            if result is None:
                # The tracking route does not know this order (yet): a pending
                # placeholder, as the tracking source shows it.
                record = self._raw_cache.get(token) or {"token": token}
            else:
                result.setdefault("token", token)
                record = result
                self._raw_cache[token] = result
            if token in finished:
                self._inactive[token] = record
            raws_by_code[token] = record
        for token in inactive_tokens:
            if token in self._inactive:
                raws_by_code[token] = self._inactive[token]

        if to_read and errors == len(to_read) and not raws_by_code:
            raise UpdateFailed("Budbee unreachable for every inbox order")

        published: list[tuple[str, dict, dict]] = []
        for token, raw, parcel in await self._async_normalize(raws_by_code):
            item = items[token]
            report_direction(item, is_outgoing(raw))
            if token in finished and not parcel["delivered"]:
                # A finished order that never reads as delivered would otherwise
                # sit among the incoming parcels for good.
                report_inactive_not_delivered(parcel["raw_status"])
                continue
            parcel["raw"] = {**parcel["raw"], "account_order": scrub(item)}
            published.append((token, parcel["raw"], parcel))

        return self._publish(published, succeeded=not to_read or errors < len(to_read))
