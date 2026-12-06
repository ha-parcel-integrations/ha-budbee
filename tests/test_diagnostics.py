"""Tests for Budbee diagnostics."""

from datetime import timedelta
from unittest.mock import MagicMock

from custom_components.budbee.diagnostics import async_get_config_entry_diagnostics
from custom_components.budbee.tracking.parcels import normalize_parcel

from .payloads import ACTIVE_CODE, box_sample


async def test_diagnostics_redacts_and_counts(hass):
    """Diagnostics get pasted into public issues — nothing identifying may survive."""
    entry = MagicMock()
    entry.options = {"parcels": [{"tracking_code": ACTIVE_CODE}]}
    entry.runtime_data.coordinator.data = [
        {**normalize_parcel(box_sample()), "contents": "Running shoes"}
    ]
    entry.runtime_data.coordinator.delivered = []
    entry.runtime_data.coordinator.outgoing = []
    entry.runtime_data.coordinator.delivered_outgoing = []
    entry.runtime_data.coordinator.delivered_codes = set()
    entry.runtime_data.coordinator.current_tier_minutes = 45
    entry.runtime_data.coordinator.update_interval = None

    result = await async_get_config_entry_diagnostics(hass, entry)

    assert result["polling"] == {
        "current_tier_minutes": 45,
        "update_interval_seconds": None,
    }
    assert result["counts"] == {
        "incoming_active": 1,
        "delivered": 0,
        "outgoing_active": 0,
        "outgoing_delivered": 0,
        "skipped_from_fetch": 0,
    }
    redacted = "**REDACTED**"
    parcel = result["incoming"][0]
    # tracking codes and payload PII are redacted, at every nesting level
    assert result["entry_options"]["parcels"][0]["tracking_code"] == redacted
    assert parcel["barcode"] == redacted
    assert parcel["contents"] == redacted
    assert parcel["url"] == redacted
    assert parcel["pickup_point"] == redacted
    assert parcel["raw"]["token"] == redacted
    assert parcel["raw"]["consumer"] == redacted
    assert parcel["raw"]["consumerAddress"] == redacted
    # the locker gives away where the user collects their parcels
    assert parcel["raw"]["lockerAddress"] == redacted
    assert parcel["raw"]["lockerAttributes"]["address"] == redacted
    # non-identifying fields survive, or the diagnostics would be useless
    assert parcel["status"] == "registered"
    assert parcel["raw_status"] == "NotStarted"
    assert parcel["raw"]["meta"]["type"] == "BOX"


async def test_diagnostics_redacts_physical_access_codes(hass):
    """A door code in a public issue is a key posted in public."""
    entry = MagicMock()
    entry.options = {}
    raw = box_sample()
    raw["lockerAttributes"]["entryAccessCode"] = "1234"
    raw["identificationAtLocker"] = {"code": "5678"}
    raw["deliveryPinCode"] = "9012"
    raw["identification"] = {"code": "3456", "needsVerification": True}
    entry.runtime_data.coordinator.data = [normalize_parcel(raw)]
    entry.runtime_data.coordinator.delivered = []
    entry.runtime_data.coordinator.outgoing = []
    entry.runtime_data.coordinator.delivered_outgoing = []
    entry.runtime_data.coordinator.delivered_codes = set()
    entry.runtime_data.coordinator.current_tier_minutes = None
    entry.runtime_data.coordinator.update_interval = None

    result = await async_get_config_entry_diagnostics(hass, entry)

    payload = result["incoming"][0]["raw"]
    assert "entryAccessCode" not in payload["lockerAttributes"]
    for key in ("identificationAtLocker", "deliveryPinCode", "identification"):
        assert key not in payload
    for secret in ("1234", "5678", "9012", "3456"):
        assert secret not in repr(result)


async def test_diagnostics_reports_the_update_interval_in_seconds(hass):
    """A fixed/auto interval must serialise as plain seconds, not a timedelta."""
    entry = MagicMock()
    entry.options = {}
    entry.runtime_data.coordinator.data = []
    entry.runtime_data.coordinator.delivered = []
    entry.runtime_data.coordinator.outgoing = []
    entry.runtime_data.coordinator.delivered_outgoing = []
    entry.runtime_data.coordinator.delivered_codes = set()
    entry.runtime_data.coordinator.current_tier_minutes = 15
    entry.runtime_data.coordinator.update_interval = timedelta(minutes=15)

    result = await async_get_config_entry_diagnostics(hass, entry)

    assert result["polling"] == {
        "current_tier_minutes": 15,
        "update_interval_seconds": 900.0,
    }


async def test_diagnostics_redacts_an_account_entry(hass):
    """The login, the account and the inbox item never reach a public issue."""
    entry = MagicMock()
    entry.data = {
        "source": "account",
        "phone": "+31600001234",
        "jwt": "test-token",
    }
    entry.options = {"delivered_filter_type": "days"}
    parcel = normalize_parcel(box_sample())
    parcel["raw"] = {
        **parcel["raw"],
        "account_order": {
            "orderToken": ACTIVE_CODE,
            "token": ACTIVE_CODE,
            "consumerId": "consumer-1",
            "name": "A Person",
            "email": "person@example.com",
            "phoneNumber": "+31600001234",
            "status": "NotStarted",
        },
    }
    entry.runtime_data.coordinator.data = [parcel]
    entry.runtime_data.coordinator.delivered = []
    entry.runtime_data.coordinator.outgoing = []
    entry.runtime_data.coordinator.delivered_outgoing = []
    entry.runtime_data.coordinator.delivered_codes = set()
    entry.runtime_data.coordinator.current_tier_minutes = 45
    entry.runtime_data.coordinator.update_interval = None

    result = await async_get_config_entry_diagnostics(hass, entry)

    redacted = "**REDACTED**"
    assert result["entry_data"] == {
        "source": "account",
        "phone": redacted,
        "jwt": redacted,
    }
    order = result["incoming"][0]["raw"]["account_order"]
    for key in ("orderToken", "token", "consumerId", "name", "email", "phoneNumber"):
        assert order[key] == redacted
    assert order["status"] == "NotStarted"
    assert "+31600001234" not in repr(result)
    assert "test-token" not in repr(result)
