"""Constants for the Budbee parcel tracker integration."""

from enum import StrEnum

from homeassistant.const import Platform

DOMAIN = "budbee"


class ParcelStatus(StrEnum):
    """Carrier-agnostic parcel status.

    **Do not extend or rename these members.** Every integration in the parcel
    suite publishes exactly this vocabulary on the ``status`` field of each
    normalised parcel, so cross-carrier automations and the aggregator can
    target ``status: out_for_delivery`` regardless of carrier. Listed in
    roughly the order a parcel moves through.
    """

    REGISTERED = "registered"  # Sender announced the parcel; not handed over yet
    IN_TRANSIT = "in_transit"  # In the carrier's network
    OUT_FOR_DELIVERY = "out_for_delivery"  # On a delivery vehicle today
    AT_PICKUP_POINT = "at_pickup_point"  # Ready to collect at a pickup location
    DELIVERED = "delivered"  # Handed over
    RETURNING = "returning"  # Failed delivery, going back to sender
    PROBLEM = "problem"  # Carrier reports an exception/issue
    UNKNOWN = "unknown"  # Raw status we have not mapped yet


PLATFORMS = [Platform.BUTTON, Platform.CALENDAR, Platform.SENSOR]

# Every optional key the parcel contract defines. CAPABILITIES below must be a
# subset of this — it exists so a typo in CAPABILITIES fails a test instead of
# silently dropping this carrier off a table on the docs site.
KNOWN_CAPABILITIES = frozenset(
    {
        "weight",
        "dimensions",
        "delivery_window",
        "pickup_point",
        "url",
        "history",
        "contents",
    }
)

# Which optional contract fields each source populates — feeds the comparison
# table on the docs site, whose generator parses this exact constant name. Keep
# in lockstep with normalize_parcel() in tracking/parcels.py: everything not
# listed comes back as a literal None there. Budbee never exposes
# weight/dimensions and has no mappable history, but does report a locker
# name and a delivery window. Both sources claim the same set because the
# account source reads every parcel through the tracking route.
CAPABILITIES_BY_VARIANT = {
    "Tracking": frozenset({"delivery_window", "pickup_point", "url"}),
    "Account": frozenset({"delivery_window", "pickup_point", "url"}),
}
CAPABILITIES = CAPABILITIES_BY_VARIANT["Tracking"]

# Which source an entry reads, chosen from the setup menu. Every entry created
# before the account source existed is a tracking hub without this key, so a
# missing CONF_SOURCE must always read as SOURCE_TRACKING — the other way round
# would turn every existing hub into an empty account hub on upgrade.
CONF_SOURCE = "source"
SOURCE_TRACKING = "tracking"
SOURCE_ACCOUNT = "account"

# Account entries store the phone number (for reauth) and the app token, and
# nothing else from the login response.
CONF_PHONE = "phone"
CONF_JWT = "jwt"

# Where users report something we do not recognise yet — an unmapped status, an
# order type outside the two known ones, a payload shape we did not expect.
# Lives here rather than in one module because both the API client and the
# parcel mapping log it.
#
# The ``?template=`` parameter matters: without it the link opens a blank form,
# and the report comes back missing the version and the log line we need.
NEW_ISSUE_URL = (
    "https://github.com/ha-parcel-integrations/ha-budbee/issues/new"
    "?template=unrecognised_status.yml"
)

# Budbee's own consumer tracking host. No key, no cookie, no auth header: the
# tracking code alone is the credential. Reading an order takes two calls —
# ``META_URL`` routes it, then one of the two read URLs below — because Budbee
# serves locker orders and door deliveries from different routes with different
# response shapes *and* different status vocabularies.
#
# The e-mail Budbee's own tracking page asks for is deliberately not collected:
# it unmasks the recipient's own name, address and phone in the response and
# nothing a parcel sensor reads. See CLAUDE.md.
API_BASE = "https://tracking.budbee.com/api"
META_URL = f"{API_BASE}/v3/orders/{{tracking_code}}/meta"
BOX_URL = f"{API_BASE}/box/{{tracking_code}}"
ORDER_URL = f"{API_BASE}/v3/orders/{{tracking_code}}"
TRACKING_URL = "https://track.budbee.com/{tracking_code}"

# The Budbee app's account routes, on the same host. The inbox routes refuse a
# request without the app's own headers, and that refusal reads like an auth
# failure, so every account request sends them.
START_LOGIN_URL = f"{API_BASE}/v2/consumers/start-registration/sms"
COMPLETE_LOGIN_URL = f"{API_BASE}/v2/consumers/complete-registration"
ME_URL = f"{API_BASE}/consumers/me"
ACTIVE_ORDERS_URL = f"{API_BASE}/consumers/orders/active"
INACTIVE_ORDERS_URL = f"{API_BASE}/consumers/orders/inactive"
APP_VERSION = "5.34.4"
APP_BUILD_NUMBER = "500"
APP_OS = "android"
# Sent when Home Assistant's language cannot be turned into a locale, and
# after Budbee refuses the one we built from it.
APP_LOCALE = "nl-NL"
APP_HEADERS = {
    "Budbee-client": "native",
    "App-Version": APP_VERSION,
    "App-Native-Version": APP_VERSION,
    "App-Native-Buildnumber": APP_BUILD_NUMBER,
    "App-OS": APP_OS,
}

# ``meta.type`` — which read route serves the order, and which status map
# applies to it. A closed two-value enum.
ORDER_TYPE_BOX = "BOX"  # to a locker; read via BOX_URL
ORDER_TYPE_DELIVERY = "DELIVERY"  # to the door; read via ORDER_URL

# The envelope every ``/v3/*`` route uses reports failures inside an HTTP 200,
# so the body's ``errorCode`` — not the status line — says whether the code is
# known. ``/box/`` is the exception: it answers a real 404.
ERROR_ORDER_NOT_FOUND = "ORDER_NOT_FOUND"

# ``consignment.type`` describes the *direction* of the shipment, not its
# destination — it reads ``DELIVERY`` on locker orders too. These two values are
# the user sending something rather than receiving it.
OUTGOING_CONSIGNMENT_TYPES = frozenset({"RETURN", "ON_DEMAND_PICKUP"})

# A return label collected from the user is outgoing whatever the consignment
# says, and it is the one outgoing signal that appears in both status maps.
STATUS_COLLECTED_SHIPPING_LABEL = "CollectedShippingLabel"

# A tracking hub's parcels live in the config entry options as a list of
# ``{tracking_code}`` dicts — the user enters the codes themselves. Kept as dicts so future per-parcel fields
# slot in without an options migration.
CONF_PARCELS = "parcels"
CONF_TRACKING_CODE = "tracking_code"
CONF_CONTENTS = "contents"

# Delivered-parcels retention: keep delivered parcels visible for the last N
# days, or keep only the N most recent — identical across the suite.
CONF_DELIVERED_FILTER_TYPE = "delivered_filter_type"
CONF_DELIVERED_FILTER_AMOUNT = "delivered_filter_amount"
DEFAULT_DELIVERED_FILTER_TYPE = "days"
DEFAULT_DELIVERED_FILTER_AMOUNT = 7

# Dynamic, status-driven polling — unconditional, no user-facing interval
# option.
#
# Quiet window: no polling between these local hours except the two anchors
# below, for overnight / end-of-day catch-up.
QUIET_WINDOW_START_HOUR = 0
QUIET_WINDOW_END_HOUR = 6

# Cadence while polling is active (minutes). Hot = at least one tracked,
# not-yet-delivered parcel (incoming or outgoing) is out_for_delivery within
# HOT_LOOKAHEAD_HOURS of its planned_from (or has no planned_from at all);
# mid = anything else still in flight. A tracking hub stops polling entirely
# when every tracked parcel is delivered or nothing is tracked (see
# tracking/coordinator.py's ``_hottest_tier_minutes``); an account hub never
# stops, because a new parcel can appear in its inbox at any time.
HOT_INTERVAL_MINUTES = 15
MID_INTERVAL_MINUTES = 45
HOT_LOOKAHEAD_HOURS = 1

# Small, stable per-install offset added to every computed interval so
# different installs don't all hit an anchor or tier boundary at the same
# second. Deterministic (hash of the config entry id), not random.
STAGGER_MINUTES = 7

# No ``include_history`` option here, unlike every other carrier in the suite.
# The locker route returns no event list, and a door delivery's ``events`` are
# free-text messages with no code to map, so the ``history`` key is permanently
# ``None`` — see ``parcels.py``. An opt-in toggle that can never produce
# anything is worse than no toggle, and accumulating a timeline locally from
# polls was rejected: it would differ per user depending on when they installed
# the integration.
