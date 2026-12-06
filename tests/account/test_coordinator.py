"""Tests for the Budbee account coordinator."""

from datetime import datetime
import logging
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import UpdateFailed
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.budbee.account.client import BudbeeAuthError
from custom_components.budbee.account.coordinator import BudbeeAccountCoordinator
from custom_components.budbee.const import (
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    CONF_SOURCE,
    DOMAIN,
    MID_INTERVAL_MINUTES,
    SOURCE_ACCOUNT,
    ParcelStatus,
)
from custom_components.budbee.tracking.api import BudbeeApiError
from custom_components.budbee.tracking.parcels import normalize_parcel
from tests.payloads import collected_sample, delivery_sample, outgoing_sample

ACTIVE = "BUDBEE100001"
FINISHED = "BUDBEE100002"


def _entry(hass) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id="consumer-1",
        data={CONF_SOURCE: SOURCE_ACCOUNT, "phone": "+31600001234", "jwt": "t"},
        options={
            CONF_DELIVERED_FILTER_TYPE: "parcels",
            CONF_DELIVERED_FILTER_AMOUNT: 10,
        },
        minor_version=2,
    )
    entry.add_to_hass(hass)
    return entry


def _coordinator(hass, active, inactive, parcels):
    account = MagicMock()
    account.async_check = AsyncMock()
    account.async_orders = AsyncMock(return_value=(active, inactive))
    client = MagicMock()
    client.forget = MagicMock()
    client.async_get_parcel = AsyncMock(side_effect=lambda token: parcels.get(token))
    return (
        BudbeeAccountCoordinator(hass, account, client, _entry(hass)),
        account,
        client,
    )


async def test_active_and_inactive_orders_are_published(hass):
    coordinator, _, _ = _coordinator(
        hass,
        [{"token": ACTIVE}],
        [{"token": FINISHED}],
        {ACTIVE: delivery_sample(ACTIVE), FINISHED: collected_sample(FINISHED)},
    )

    active = await coordinator._async_update_data()

    assert [p["barcode"] for p in active] == [ACTIVE]
    assert [p["barcode"] for p in coordinator.delivered] == [FINISHED]
    assert active[0]["raw"]["account_order"] == {"token": ACTIVE}
    assert active[0]["raw"]["meta"]["type"] == "DELIVERY"
    assert coordinator.outgoing == []
    assert coordinator.known_codes == {ACTIVE, FINISHED}


async def test_account_parcel_matches_the_tracking_source(hass):
    """The same order normalises identically in both sources, bar the inbox item."""
    coordinator, _, _ = _coordinator(
        hass, [{"token": ACTIVE}], [], {ACTIVE: delivery_sample(ACTIVE)}
    )
    parcel = (await coordinator._async_update_data())[0]
    expected = normalize_parcel(delivery_sample(ACTIVE))
    assert {k: v for k, v in parcel.items() if k != "raw"} == {
        k: v for k, v in expected.items() if k != "raw"
    }


async def test_inactive_order_is_read_once_and_then_cached(hass):
    coordinator, _, client = _coordinator(
        hass,
        [{"token": ACTIVE}],
        [{"token": FINISHED}],
        {ACTIVE: delivery_sample(ACTIVE), FINISHED: collected_sample(FINISHED)},
    )

    await coordinator._async_update_data()
    await coordinator._async_update_data()

    reads = [call.args[0] for call in client.async_get_parcel.call_args_list]
    assert reads.count(ACTIVE) == 2
    assert reads.count(FINISHED) == 1
    assert [p["barcode"] for p in coordinator.delivered] == [FINISHED]
    assert coordinator.delivered_codes == {FINISHED}


async def test_orders_that_leave_the_inbox_are_forgotten(hass):
    coordinator, account, client = _coordinator(
        hass,
        [{"token": ACTIVE}],
        [{"token": FINISHED}],
        {ACTIVE: delivery_sample(ACTIVE), FINISHED: collected_sample(FINISHED)},
    )
    await coordinator._async_update_data()

    account.async_orders.return_value = ([], [])
    assert await coordinator._async_update_data() == []

    client.forget.assert_any_call(ACTIVE)
    assert coordinator.delivered == []
    assert coordinator.delivered_codes == set()


async def test_item_without_a_token_is_skipped_with_a_warning(hass, caplog):
    caplog.set_level(logging.WARNING)
    coordinator, _, client = _coordinator(
        hass,
        [{"id": 7}, {"token": ACTIVE}, {"token": ACTIVE}],
        [],
        {ACTIVE: delivery_sample(ACTIVE)},
    )

    active = await coordinator._async_update_data()

    assert [p["barcode"] for p in active] == [ACTIVE]
    assert client.async_get_parcel.await_count == 1
    assert "keys=id" in caplog.text


async def test_unresolvable_token_becomes_a_pending_placeholder(hass):
    coordinator, _, _ = _coordinator(hass, [{"token": ACTIVE}], [], {})

    active = await coordinator._async_update_data()

    assert len(active) == 1
    assert active[0]["barcode"] == ACTIVE
    assert active[0]["status"] is ParcelStatus.UNKNOWN
    assert active[0]["raw"] == {
        "token": ACTIVE,
        "account_order": {"token": ACTIVE},
    }


async def test_finished_order_that_is_not_delivered_is_not_published(hass, caplog):
    caplog.set_level(logging.WARNING)
    coordinator, _, client = _coordinator(
        hass,
        [],
        [{"token": FINISHED}, {"token": "BUDBEE100003"}],
        {FINISHED: delivery_sample(FINISHED, state="Miss")},
    )

    assert await coordinator._async_update_data() == []
    assert coordinator.delivered == []
    assert "status=Miss" in caplog.text
    # Unresolvable finished orders are not retried on every poll either.
    await coordinator._async_update_data()
    assert client.async_get_parcel.await_count == 2


async def test_first_sighting_warning_fires_once(hass, caplog):
    caplog.set_level(logging.WARNING)
    coordinator, _, _ = _coordinator(
        hass, [{"token": ACTIVE}], [], {ACTIVE: delivery_sample(ACTIVE)}
    )

    await coordinator._async_update_data()
    await coordinator._async_update_data()

    warnings = [r for r in caplog.records if "first parcel seen" in r.message]
    assert len(warnings) == 1
    assert "token: str" in warnings[0].message


async def test_an_empty_inbox_reports_no_shape(hass, caplog):
    caplog.set_level(logging.WARNING)
    coordinator, _, _ = _coordinator(hass, [], [], {})
    assert await coordinator._async_update_data() == []
    assert "first parcel seen" not in caplog.text


async def test_outgoing_looking_order_stays_incoming_with_a_warning(hass, caplog):
    caplog.set_level(logging.WARNING)
    coordinator, _, _ = _coordinator(
        hass, [{"token": ACTIVE}], [], {ACTIVE: outgoing_sample(ACTIVE)}
    )

    active = await coordinator._async_update_data()

    assert [p["barcode"] for p in active] == [ACTIVE]
    assert coordinator.outgoing == []
    assert "tracking route reads it as outgoing" in caplog.text


async def test_rejected_token_starts_reauth_and_keeps_the_inbox(hass):
    """An empty inbox behind a bad token must never be published."""
    coordinator, account, _ = _coordinator(
        hass, [{"token": ACTIVE}], [], {ACTIVE: delivery_sample(ACTIVE)}
    )
    await coordinator.async_refresh()
    assert len(coordinator.data) == 1

    account.async_check.side_effect = BudbeeAuthError
    account.async_orders.return_value = ([], [])
    with pytest.raises(ConfigEntryAuthFailed):
        await coordinator._async_update_data()
    assert len(coordinator.data) == 1
    assert coordinator.update_interval is not None


@pytest.mark.parametrize("error", [BudbeeApiError("HTTP 500"), aiohttp.ClientError()])
async def test_unreachable_account_is_update_failed(hass, error):
    coordinator, account, _ = _coordinator(hass, [], [], {})
    account.async_orders.side_effect = error
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_failed_reads_keep_the_last_record(hass):
    coordinator, _, client = _coordinator(
        hass, [{"token": ACTIVE}], [], {ACTIVE: delivery_sample(ACTIVE)}
    )
    await coordinator._async_update_data()
    last_success = coordinator.last_success_time

    client.async_get_parcel.side_effect = BudbeeApiError("HTTP 500")
    active = await coordinator._async_update_data()

    assert [p["barcode"] for p in active] == [ACTIVE]
    assert coordinator.last_success_time == last_success


async def test_every_read_failing_without_a_cache_is_update_failed(hass):
    coordinator, _, client = _coordinator(hass, [{"token": ACTIVE}], [], {})
    client.async_get_parcel.side_effect = aiohttp.ClientError()
    with pytest.raises(UpdateFailed):
        await coordinator._async_update_data()


async def test_an_unexpected_read_error_propagates(hass):
    coordinator, _, client = _coordinator(hass, [{"token": ACTIVE}], [], {})
    client.async_get_parcel.side_effect = KeyError("bug")
    with pytest.raises(KeyError):
        await coordinator._async_update_data()


async def test_an_account_keeps_polling_with_nothing_in_flight(hass):
    coordinator, _, _ = _coordinator(
        hass, [], [{"token": FINISHED}], {FINISHED: collected_sample(FINISHED)}
    )
    noon = datetime(2026, 5, 1, 12, 0).astimezone()
    with patch(
        "custom_components.budbee.tracking.coordinator.dt_util.now", return_value=noon
    ):
        await coordinator._async_update_data()

    assert coordinator.current_tier_minutes == MID_INTERVAL_MINUTES
    assert coordinator.update_interval is not None


async def test_a_cancelled_finished_order_is_left_out_quietly(hass, caplog):
    caplog.set_level(logging.WARNING)
    coordinator, _, client = _coordinator(
        hass,
        [],
        [{"token": FINISHED, "consignment": {"cancelled": True}}],
        {FINISHED: delivery_sample(FINISHED)},
    )

    await coordinator._async_update_data()

    assert coordinator.delivered == []
    assert coordinator.known_codes == set()
    client.async_get_parcel.assert_not_awaited()
    assert "finished Budbee order" not in caplog.text


async def test_the_inbox_item_is_published_without_access_codes(hass):
    coordinator, _, _ = _coordinator(
        hass,
        [{"token": ACTIVE, "consignment": {"doorCode": "42"}}],
        [],
        {ACTIVE: delivery_sample(ACTIVE)},
    )

    active = await coordinator._async_update_data()

    assert active[0]["raw"]["account_order"] == {"token": ACTIVE, "consignment": {}}
