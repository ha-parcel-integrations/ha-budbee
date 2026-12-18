"""Reading the Budbee app inbox items.

The item's key set was confirmed on a Swedish door delivery (2026-12-17); an
outgoing order and a cancelled one have not been seen. The parcel itself is always read
through the tracking route and normalised there, so both sources publish the
same parcel for the same order. Every warning logs key names, types or status
words only: an inbox item can carry an address and a door code.
"""

from __future__ import annotations

import logging
from typing import Any

from ..const import NEW_ISSUE_URL

_LOGGER = logging.getLogger(__name__)

# The app keys its inbox rows on ``token`` (confirmed on a real item);
# ``orderToken`` only appears on the tracking payload and stays a fallback.
TOKEN_KEYS = ("token", "orderToken")

# An inbox item's ``type`` is the delivery mode (DELIVERY/BOX), not a
# direction, so only these keys could hint at an order the user is sending.
_DIRECTION_KEYS = frozenset({"sender", "direction", "role"})

_warned: set[str] = set()


def _warn_once(key: str, message: str, *args: Any) -> None:
    """Log ``message`` as a WARNING the first time ``key`` comes up."""
    if key in _warned:
        return
    _warned.add(key)
    _LOGGER.warning(message + "\n  Please report it: %s", *args, NEW_ISSUE_URL)  # noqa: G003


def order_token(item: Any) -> str | None:
    """Return the order token of an inbox item, or ``None`` with a warning."""
    if isinstance(item, dict):
        for key in TOKEN_KEYS:
            value = item.get(key)
            if isinstance(value, str) and value.strip():
                return value.strip()
            if isinstance(value, int) and not isinstance(value, bool):
                return str(value)
    _warn_once(
        f"inbox:no-token:{_shape(item)}",
        "A Budbee inbox order has no order token we can read, so it is not "
        "shown. Please tell us which key holds it."
        "\n  keys=%s",
        _shape(item),
    )
    return None


def report_direction(item: Any, record_is_outgoing: bool) -> None:
    """Warn once when an inbox order looks like one the user is sending.

    Account parcels are always published as incoming; this only asks for the
    evidence that would show whether the inbox also lists outgoing orders.
    """
    if not isinstance(item, dict):
        return
    signals = sorted(key for key in item if key in _DIRECTION_KEYS)
    if record_is_outgoing:
        signals.append("tracking route reads it as outgoing")
    if signals:
        _warn_once(
            "inbox:direction",
            "A Budbee inbox order carries a sign that it may be one you are "
            "sending. It is shown as incoming; please tell us whether that is "
            "right."
            "\n  signals=%s",
            signals,
        )


def is_cancelled(item: Any) -> bool:
    """Return whether an inbox item marks its order as cancelled."""
    if not isinstance(item, dict):
        return False
    if item.get("cancelled") is True:
        return True
    # A real item carries ``cancelled`` at the top level and ``consignment``
    # as null; the nested flag is the tracking payload's place for it.
    consignment = item.get("consignment")
    return isinstance(consignment, dict) and consignment.get("cancelled") is True


def report_inactive_not_delivered(raw_status: str | None) -> None:
    """Warn once per status about a finished order that was not delivered."""
    _warn_once(
        f"inbox:inactive:{raw_status}",
        "A finished Budbee order does not read as delivered, so it is not "
        "shown. Please tell us what happened to the parcel."
        "\n  status=%s",
        raw_status,
    )


def _shape(item: Any) -> str:
    if isinstance(item, dict):
        return ",".join(sorted(str(key) for key in item))
    return type(item).__name__
