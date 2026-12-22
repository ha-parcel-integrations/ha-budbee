"""Tests for the pure parcel-mapping helpers.

These need no Home Assistant instance — the whole point of keeping
``parcels.py`` free of I/O is that the carrier-specific mapping (the part you
rewrite per carrier) can be tested as plain functions.
"""

from datetime import UTC, datetime, timedelta, timezone

from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.budbee.const import (
    CAPABILITIES,
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    DOMAIN,
    KNOWN_CAPABILITIES,
    ORDER_TYPE_BOX,
    ORDER_TYPE_DELIVERY,
    ParcelStatus,
)
from custom_components.budbee.tracking.parcels import (
    apply_delivered_filter,
    is_outgoing,
    map_parcel_status,
    normalize_parcel,
    order_type,
    parse_iso,
    scrub,
    sort_parcels_by_ts,
    to_iso_timestamp,
    unmasked,
    zone_name,
)
from tests.payloads import (
    ACTIVE_CODE,
    DELIVERED_CODE,
    DELIVERY_CODE,
    box_sample,
    collected_sample,
    delivery_sample,
    outgoing_sample,
    waiting_sample,
)

# ---------------------------------------------------------------------------
# order_type — which status map applies
# ---------------------------------------------------------------------------


def test_order_type_comes_from_meta():
    assert order_type(box_sample()) == ORDER_TYPE_BOX
    assert order_type(delivery_sample()) == ORDER_TYPE_DELIVERY


def test_order_type_ignores_consignment_type():
    """``consignment.type`` is direction, not destination.

    A real locker order reports ``consignment.type: DELIVERY``. Reading that as
    the order type would apply the door map and announce a delivery while the
    parcel is still in the box.
    """
    raw = box_sample()
    assert raw["consignment"]["type"] == "DELIVERY"
    assert order_type(raw) == ORDER_TYPE_BOX


def test_order_type_falls_back_to_the_payload_shape():
    """Without a usable meta, the shape decides: a dict status is a door order."""
    box = box_sample()
    del box["meta"]
    assert order_type(box) == ORDER_TYPE_BOX

    door = delivery_sample()
    door["meta"] = {"type": "SOMETHING_NEW"}
    assert order_type(door) == ORDER_TYPE_DELIVERY

    assert order_type({"token": "X", "meta": "not-a-dict"}) == ORDER_TYPE_BOX


# ---------------------------------------------------------------------------
# map_parcel_status — two vocabularies
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("NotStarted", ParcelStatus.REGISTERED),
        ("OnRouteCollection", ParcelStatus.IN_TRANSIT),
        ("Collected", ParcelStatus.IN_TRANSIT),
        ("CrossDocked", ParcelStatus.IN_TRANSIT),
        ("OnRouteDelivery", ParcelStatus.OUT_FOR_DELIVERY),
        ("Delivered", ParcelStatus.DELIVERED),
        ("Miss", ParcelStatus.PROBLEM),
        ("Backordered", ParcelStatus.PROBLEM),
        ("CollectedShippingLabel", ParcelStatus.IN_TRANSIT),
        ("ReturnedToTerminal", ParcelStatus.IN_TRANSIT),
        ("ReturnedToMerchant", ParcelStatus.RETURNING),
    ],
)
def test_delivery_status_map_is_complete(code, expected):
    assert map_parcel_status(code, ORDER_TYPE_DELIVERY) == expected


@pytest.mark.parametrize(
    ("code", "expected"),
    [
        ("NotStarted", ParcelStatus.REGISTERED),
        ("Pending", ParcelStatus.REGISTERED),
        ("Collected", ParcelStatus.IN_TRANSIT),
        ("CollectedShippingLabel", ParcelStatus.IN_TRANSIT),
        ("DroppedOff", ParcelStatus.IN_TRANSIT),
        ("Delivered", ParcelStatus.AT_PICKUP_POINT),
        ("PickedUp", ParcelStatus.DELIVERED),
        ("Undelivered", ParcelStatus.PROBLEM),
        ("ReturnedToTerminal", ParcelStatus.IN_TRANSIT),
        ("ReturnedToMerchant", ParcelStatus.RETURNING),
    ],
)
def test_box_status_map_is_complete(code, expected):
    assert map_parcel_status(code, ORDER_TYPE_BOX) == expected


def test_delivered_means_different_things_per_order_type():
    """The trap this carrier is built around, asserted directly."""
    assert map_parcel_status("Delivered", ORDER_TYPE_BOX) == (
        ParcelStatus.AT_PICKUP_POINT
    )
    assert map_parcel_status("Delivered", ORDER_TYPE_DELIVERY) == (
        ParcelStatus.DELIVERED
    )


def test_map_parcel_status_missing_is_unknown():
    assert map_parcel_status(None) == ParcelStatus.UNKNOWN
    assert map_parcel_status("") == ParcelStatus.UNKNOWN


def test_map_parcel_status_unmapped_is_unknown():
    assert map_parcel_status("Teleported") == ParcelStatus.UNKNOWN


def test_unmapped_status_warns_once_per_order_type(caplog):
    assert map_parcel_status("Abducted", ORDER_TYPE_BOX) == ParcelStatus.UNKNOWN
    assert map_parcel_status("Abducted", ORDER_TYPE_BOX) == ParcelStatus.UNKNOWN
    assert caplog.text.count("Abducted") == 1
    assert "issues/new" in caplog.text
    # A value unknown on the other route is separate news.
    map_parcel_status("Abducted", ORDER_TYPE_DELIVERY)
    assert caplog.text.count("Abducted") == 2


# ---------------------------------------------------------------------------
# small helpers
# ---------------------------------------------------------------------------


def test_parse_iso_handles_z_naive_and_garbage():
    assert parse_iso("2026-04-29T13:12:42Z").tzinfo is not None
    # A naive value is assumed UTC so mixed lists still sort.
    assert parse_iso("2026-04-29T13:12:42").tzinfo == UTC
    assert parse_iso("not-a-date") is None
    assert parse_iso(None) is None


def test_to_iso_timestamp_passes_iso_through_and_converts_epochs():
    assert to_iso_timestamp("2026-04-29T13:12:42Z") == "2026-04-29T13:12:42Z"
    assert to_iso_timestamp(1784203767167) == "2026-07-16T12:09:27.167000+00:00"
    assert to_iso_timestamp(None) is None
    assert to_iso_timestamp(10**20) is None  # out of range -> None, never raises


def test_unmasked_treats_budbees_mask_as_absent():
    assert unmasked("Example Shop") == "Example Shop"
    assert unmasked("*****") is None
    assert unmasked("   ") is None
    assert unmasked(None) is None
    assert unmasked(42) is None


# ---------------------------------------------------------------------------
# is_outgoing
# ---------------------------------------------------------------------------


def test_incoming_locker_order_is_not_outgoing():
    assert is_outgoing(box_sample()) is False


@pytest.mark.parametrize("consignment_type", ["RETURN", "ON_DEMAND_PICKUP"])
def test_consignment_type_marks_a_shipment_outgoing(consignment_type):
    raw = box_sample()
    raw["consignment"]["type"] = consignment_type
    assert is_outgoing(raw) is True


def test_collected_shipping_label_marks_a_shipment_outgoing():
    raw = box_sample(status="CollectedShippingLabel")
    assert is_outgoing(raw) is True


def test_is_outgoing_survives_a_payload_without_a_consignment():
    assert is_outgoing({"token": "X"}) is False
    assert is_outgoing({"token": "X", "consignment": "nonsense"}) is False


# ---------------------------------------------------------------------------
# normalize_parcel — the canonical contract
# ---------------------------------------------------------------------------

CANONICAL_KEYS = [
    "carrier",
    "barcode",
    "sender",
    "receiver",
    "contents",
    "status",
    "raw_status",
    "delivered",
    "delivered_at",
    "planned_from",
    "planned_to",
    "pickup",
    "pickup_point",
    "url",
    "weight",
    "dimensions",
    "history",
    "raw",
]


def test_normalize_publishes_exactly_the_canonical_keys():
    """The aggregator and cross-carrier dashboards depend on this key set."""
    assert list(normalize_parcel(box_sample())) == CANONICAL_KEYS
    assert list(normalize_parcel(delivery_sample())) == CANONICAL_KEYS


def test_normalize_box_order_in_transit():
    parcel = normalize_parcel(box_sample())
    assert parcel["carrier"] == "Budbee"
    assert parcel["barcode"] == ACTIVE_CODE
    assert parcel["sender"] == "Example Shop"
    assert parcel["status"] == ParcelStatus.REGISTERED
    assert parcel["raw_status"] == "NotStarted"
    assert parcel["delivered"] is False
    assert parcel["url"] == f"https://track.budbee.com/{ACTIVE_CODE}"
    # No eta yet at NotStarted, so no window. latestPickupDate is a collection
    # deadline, never a delivery window, and stays under raw regardless.
    assert parcel["planned_from"] is None
    assert parcel["planned_to"] is None
    # Never exposed by this carrier.
    assert parcel["weight"] is None
    assert parcel["dimensions"] is None
    # No events[] on either route, and no locally invented timeline.
    assert parcel["history"] is None


def test_normalize_masks_are_not_names():
    """The keyless read masks the recipient — that must read as 'not exposed'."""
    parcel = normalize_parcel(box_sample())
    assert parcel["receiver"] is None
    assert parcel["contents"] is None
    assert normalize_parcel(delivery_sample())["receiver"] is None


def test_normalize_box_order_waiting_in_the_locker():
    parcel = normalize_parcel(waiting_sample())
    assert parcel["raw_status"] == "Delivered"
    # Budbee says "Delivered"; the parcel is in a hatch, not in the hallway.
    assert parcel["status"] == ParcelStatus.AT_PICKUP_POINT
    assert parcel["delivered"] is False
    assert parcel["delivered_at"] is None
    assert parcel["pickup"] is True
    assert parcel["pickup_point"] == "Budbee Box Example Supermarket"


def test_normalize_box_order_dropped_off_is_in_transit_not_pickup():
    """Regression: a locker drop-off is not the recipient's pickup point.

    ``DroppedOff`` is a person placing the parcel into a locker for a driver to
    collect — the sender's hand-over, hours before the parcel goes anywhere
    near the recipient's locker. Only ``Delivered`` means waiting for you.
    """
    parcel = normalize_parcel(box_sample(status="DroppedOff"))
    assert parcel["status"] == ParcelStatus.IN_TRANSIT
    assert parcel["planned_from"] is None


def test_normalize_returned_to_terminal_is_in_transit_on_both_order_types():
    """Regression: "Returned" names terminal arrival, not a reversal."""
    box_parcel = normalize_parcel(box_sample(status="ReturnedToTerminal"))
    assert box_parcel["status"] == ParcelStatus.IN_TRANSIT

    delivery_parcel = normalize_parcel(delivery_sample(state="ReturnedToTerminal"))
    assert delivery_parcel["status"] == ParcelStatus.IN_TRANSIT


def test_normalize_box_order_is_delivered_only_once_picked_up():
    parcel = normalize_parcel(collected_sample())
    assert parcel["status"] == ParcelStatus.DELIVERED
    assert parcel["delivered"] is True
    assert parcel["delivered_at"] == "2026-04-29T13:12:42Z"
    assert parcel["barcode"] == DELIVERED_CODE


def test_normalize_locker_without_a_name_has_no_pickup_point():
    raw = box_sample()
    raw["lockerAddress"]["name"] = None
    raw["lockerAttributes"]["address"]["name"] = None
    parcel = normalize_parcel(raw)
    assert parcel["pickup"] is True
    assert parcel["pickup_point"] is None


def test_normalize_without_a_locker_has_no_pickup_point():
    raw = box_sample()
    del raw["lockerAddress"]
    del raw["lockerAttributes"]
    assert normalize_parcel(raw)["pickup_point"] is None


def test_normalize_delivery_order_has_the_consignment_window():
    parcel = normalize_parcel(delivery_sample())
    assert parcel["barcode"] == DELIVERY_CODE
    assert parcel["status"] == ParcelStatus.OUT_FOR_DELIVERY
    assert parcel["raw_status"] == "OnRouteDelivery"
    assert parcel["planned_from"] == "2026-04-29T13:00:00Z"
    assert parcel["planned_to"] == "2026-04-29T15:00:00Z"
    assert parcel["pickup"] is False
    assert parcel["pickup_point"] is None


def test_normalize_delivery_order_delivered_drops_the_window():
    parcel = normalize_parcel(delivery_sample(state="Delivered"))
    assert parcel["delivered"] is True
    assert parcel["delivered_at"] == "2026-04-29T13:12:42Z"
    # The ETA is meaningless once the parcel has arrived.
    assert parcel["planned_from"] is None
    assert parcel["planned_to"] is None


def test_normalize_point_estimate_ends_at_the_end_of_that_day():
    raw = delivery_sample()
    raw["consignment"]["stop"] = raw["consignment"]["start"]
    parcel = normalize_parcel(raw)
    assert parcel["planned_from"] == "2026-04-29T13:00:00Z"
    assert parcel["planned_to"] == "2026-04-29T23:59:59+02:00"


def test_unknown_time_zone_falls_back_to_the_home_assistant_zone():
    raw = delivery_sample()
    raw["timeZone"] = "Not/AZone"
    raw["consignment"]["stop"] = raw["consignment"]["start"]
    assert normalize_parcel(raw)["planned_to"] is not None


def test_resolved_zones_are_used_and_an_unresolved_one_falls_back():
    raw = delivery_sample()
    raw["timeZone"] = "Europe/Stockholm"
    raw["consignment"]["stop"] = raw["consignment"]["start"]
    named = normalize_parcel(
        raw, zones={"Europe/Stockholm": timezone(timedelta(hours=5))}
    )
    unresolved = normalize_parcel(raw, zones={"Europe/Stockholm": None})
    assert named["planned_to"].endswith("+05:00")
    assert unresolved["planned_to"] is not None
    assert zone_name(raw) == "Europe/Stockholm"
    assert zone_name({"timeZone": 5}) is None


def test_capabilities_are_known_values():
    """A typo here would silently misreport this carrier on the docs site."""
    assert CAPABILITIES <= KNOWN_CAPABILITIES


def test_capabilities_match_the_locker_and_window_support():
    """CAPABILITIES must agree with test_normalize_locker_without_a_name_has_no_pickup_point
    and test_normalize_delivery_order_has_the_consignment_window — Budbee never
    exposes weight/dimensions/history."""
    assert {"delivery_window", "pickup_point", "url"} == CAPABILITIES


def test_normalize_pending_placeholder():
    """A tracked-but-not-yet-registered code still yields a full parcel dict."""
    parcel = normalize_parcel({"token": "BUDBEE000001"})
    assert parcel["barcode"] == "BUDBEE000001"
    assert parcel["status"] == ParcelStatus.UNKNOWN
    assert parcel["delivered"] is False
    assert parcel["raw_status"] is None
    assert parcel["url"] == "https://track.budbee.com/BUDBEE000001"


def test_normalize_keeps_raw_payload():
    raw = box_sample()
    assert normalize_parcel(raw)["raw"] == scrub(raw)


def test_normalize_outgoing_shipment():
    parcel = normalize_parcel(outgoing_sample())
    assert is_outgoing(parcel["raw"]) is True
    assert parcel["status"] == ParcelStatus.IN_TRANSIT


# ---------------------------------------------------------------------------
# sort_parcels_by_ts
# ---------------------------------------------------------------------------


def test_sort_parcels_ascending_puts_unparseable_last():
    parcels = [
        {"barcode": "a", "planned_from": "2026-05-02T10:00:00Z"},
        {"barcode": "b", "planned_from": None},
        {"barcode": "c", "planned_from": "2026-05-01T10:00:00Z"},
    ]
    ordered = [p["barcode"] for p in sort_parcels_by_ts(parcels, "planned_from")]
    assert ordered == ["c", "a", "b"]


def test_sort_parcels_descending_still_puts_unparseable_last():
    parcels = [
        {"barcode": "a", "delivered_at": "2026-05-02T10:00:00Z"},
        {"barcode": "b", "delivered_at": "nonsense"},
        {"barcode": "c", "delivered_at": "2026-05-01T10:00:00Z"},
    ]
    ordered = [
        p["barcode"]
        for p in sort_parcels_by_ts(parcels, "delivered_at", descending=True)
    ]
    assert ordered == ["a", "c", "b"]


# ---------------------------------------------------------------------------
# apply_delivered_filter
# ---------------------------------------------------------------------------


def _entry(filter_type: str, amount: int) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        options={
            CONF_DELIVERED_FILTER_TYPE: filter_type,
            CONF_DELIVERED_FILTER_AMOUNT: amount,
        },
        unique_id=DOMAIN,
    )


def _delivered_pair() -> list[dict]:
    now = datetime.now(UTC)
    return [
        {"barcode": "RECENT", "delivered_at": (now - timedelta(days=1)).isoformat()},
        {"barcode": "OLD", "delivered_at": (now - timedelta(days=30)).isoformat()},
    ]


def test_delivered_filter_by_days():
    kept = apply_delivered_filter(_delivered_pair(), _entry("days", 7))
    assert [p["barcode"] for p in kept] == ["RECENT"]


def test_delivered_filter_by_count():
    parcels = _delivered_pair()
    assert apply_delivered_filter(parcels, _entry("parcels", 1)) == parcels[:1]


def test_delivered_filter_keeps_unparseable_timestamp():
    """Better to show a parcel with a broken date than to silently drop it."""
    parcels = [{"barcode": "WEIRD", "delivered_at": "nonsense"}]
    assert apply_delivered_filter(parcels, _entry("days", 7)) == parcels


# ---------------------------------------------------------------------------
# unconfirmed-data reporting — every unverified shape has to ask for evidence
# ---------------------------------------------------------------------------


def test_unexpected_payload_field_is_reported(caplog):
    raw = box_sample()
    raw["somethingNew"] = {"nested": 1}
    normalize_parcel(raw)
    assert "somethingNew" in caplog.text
    assert "issues/new" in caplog.text
    # keys only — the payload carries an address
    assert "Voorbeeldstraat" not in caplog.text


def test_unexpected_payload_field_is_reported_once(caplog):
    raw = box_sample()
    raw["somethingNew"] = 1
    normalize_parcel(raw)
    normalize_parcel(raw)
    assert caplog.text.count("somethingNew") == 1


def test_keys_of_a_live_door_delivery_are_known(caplog):
    raw = delivery_sample()
    for key in (
        "orderToken",
        "authorized",
        "preface",
        "residenceId",
        "orderMiss",
        "recallReason",
        "rating",
        "events",
    ):
        raw[key] = None
    normalize_parcel(raw)
    assert "payload field we do not know" not in caplog.text


def test_locker_collection_no_longer_asks_about_the_timestamp(caplog):
    """What ``deliveredAt`` means on a box order was confirmed live (collection,
    not drop) on 2026-08-08 — the one-shot warning that asked is retired."""
    normalize_parcel(collected_sample())
    assert "collected" not in caplog.text.lower()


def test_unroutable_order_reports_the_guess(caplog):
    raw = box_sample()
    del raw["meta"]
    normalize_parcel(raw)
    assert "guessed" in caplog.text.lower()


def test_sibling_brand_is_reported(caplog):
    """Instabox/Porterbuddy share this backend — confirmation is wanted."""
    raw = box_sample()
    raw["meta"] = {**raw["meta"], "brand": "PORTERBUDDY"}
    normalize_parcel(raw)
    assert "PORTERBUDDY" in caplog.text


def test_eta_on_a_locker_order_becomes_planned_from(caplog):
    """Confirmed live 2026-08-08: ``eta`` is the delivery-into-locker time."""
    raw = box_sample()
    raw["eta"] = "2026-04-29T13:40:00Z"
    parcel = normalize_parcel(raw)
    assert parcel["planned_from"] == "2026-04-29T13:40:00Z"
    assert parcel["planned_to"] == "2026-04-29T23:59:59+02:00"
    assert "ETA" in caplog.text


def test_eta_is_suppressed_once_picked_up():
    raw = collected_sample()
    raw["eta"] = "2026-04-29T13:40:00Z"
    parcel = normalize_parcel(raw)
    assert parcel["planned_from"] is None
    assert parcel["planned_to"] is None


def test_eta_is_suppressed_once_in_the_locker():
    raw = waiting_sample()
    raw["eta"] = "2026-04-29T13:40:00Z"
    parcel = normalize_parcel(raw)
    assert parcel["planned_from"] is None
    assert parcel["planned_to"] is None


def test_pending_placeholder_reports_nothing(caplog):
    """A not-yet-registered code is a normal state, not a finding."""
    normalize_parcel({"token": "BUDBEE000001"})
    assert caplog.text == ""


def test_a_known_door_delivery_logs_nothing(caplog):
    """The door payload is confirmed; a known shape is not a finding."""
    normalize_parcel(delivery_sample())
    assert caplog.text == ""


def test_not_started_door_parcel_held_by_budbee_is_in_transit():
    """Budbee keeps ``NotStarted`` for hours after it has the parcel."""
    parcel = normalize_parcel(delivery_sample(state="NotStarted"))
    assert parcel["status"] == ParcelStatus.IN_TRANSIT
    assert parcel["raw_status"] == "NotStarted"


def test_not_started_door_parcel_still_at_the_shop_is_registered():
    raw = delivery_sample(state="NotStarted")
    raw["orderLocation"]["parcelsPickedUpFromMerchant"] = False
    assert normalize_parcel(raw)["status"] == ParcelStatus.REGISTERED


def test_not_started_locker_parcel_ignores_the_door_flag():
    raw = box_sample()
    raw["orderLocation"]["parcelsPickedUpFromMerchant"] = True
    assert normalize_parcel(raw)["status"] == ParcelStatus.REGISTERED


def test_collected_door_parcel_on_its_window_day_is_out_for_delivery():
    """``Collected`` came only after the driver loaded the parcel that day."""
    raw = delivery_sample(state="Collected")
    start = dt_util.now().replace(microsecond=0)
    raw["consignment"]["start"] = start.isoformat()
    raw["consignment"]["stop"] = (start + timedelta(hours=1)).isoformat()
    assert normalize_parcel(raw)["status"] == ParcelStatus.OUT_FOR_DELIVERY


def test_collected_door_parcel_before_its_window_day_is_in_transit():
    raw = delivery_sample(state="Collected")
    start = dt_util.now() + timedelta(days=3)
    raw["consignment"]["start"] = start.isoformat()
    raw["consignment"]["stop"] = (start + timedelta(hours=1)).isoformat()
    assert normalize_parcel(raw)["status"] == ParcelStatus.IN_TRANSIT


def test_collected_door_parcel_without_a_window_is_in_transit():
    raw = delivery_sample(state="Collected")
    raw["consignment"] = None
    assert normalize_parcel(raw)["status"] == ParcelStatus.IN_TRANSIT


def test_live_locker_fields_are_known(caplog):
    """Fields a real locker order turned out to carry must not warn."""
    normalize_parcel(box_sample())
    assert "lockerBrands" not in caplog.text


def test_access_codes_never_reach_raw():
    raw = delivery_sample("BUDBEE100001")
    raw["identification"] = {"code": "PIN-A"}
    raw["deliveryPinCode"] = "PIN-B"
    raw["consignment"] = {**raw.get("consignment", {}), "doorCode": "PIN-C"}
    raw["lockerAttributes"] = {
        "entryAccessCode": "PIN-D",
        "identificationAtLocker": "x",
    }
    raw["consumerAddress"] = {"street": "*****", "coordinate": {"latitude": 1}}

    parcel = normalize_parcel(raw)

    flat = repr(parcel["raw"])
    for secret in ("PIN-", "entryAccessCode", "identificationAtLocker"):
        assert secret not in flat
    assert parcel["raw"]["consumerAddress"]["coordinate"] == {"latitude": 1}
    assert raw["deliveryPinCode"] == "PIN-B"
