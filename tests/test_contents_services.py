"""Tests for the contents action, the track_parcel field and the store lifecycle."""

from datetime import timedelta
from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.event import async_track_state_change_event
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    async_fire_time_changed,
)

from custom_components.budbee.account.client import BudbeeAccountClient
from custom_components.budbee.const import (
    CONF_JWT,
    CONF_PARCELS,
    CONF_PHONE,
    CONF_SOURCE,
    CONF_TRACKING_CODE,
    DOMAIN,
    SOURCE_ACCOUNT,
)
from custom_components.budbee.tracking.coordinator import BudbeeCoordinator
from custom_components.budbee.tracking.parcels import normalize_parcel as real_normalize

from .payloads import (
    ACTIVE_CODE,
    DELIVERED_CODE,
    box_sample,
    collected_sample,
    outgoing_sample,
)

CLIENT = "custom_components.budbee.tracking.api.BudbeeApiClient"
REFRESH = f"{BudbeeCoordinator.__module__}.BudbeeCoordinator"
UNTRACKED = "BUDBEE555555"
STORE_KEY = f"{DOMAIN}.contents.%s"


def _config_entry(parcels: list[dict]) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        options={CONF_PARCELS: parcels},
    )


async def _setup(hass, codes: list[str] | None = None) -> MockConfigEntry:
    entry = _config_entry([{CONF_TRACKING_CODE: code} for code in codes or []])
    entry.add_to_hass(hass)
    with patch(f"{CLIENT}.async_get_parcel", new=AsyncMock(return_value=box_sample())):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def _call(hass, service: str, data: dict) -> None:
    with patch(
        f"{CLIENT}.async_get_parcel",
        new=AsyncMock(side_effect=lambda code: box_sample(code)),
    ):
        await hass.services.async_call(DOMAIN, service, data, blocking=True)
        await hass.async_block_till_done()
        # A refresh requested inside the debouncer's cooldown runs after it.
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=30))
        await hass.async_block_till_done()


def _contents(entry: MockConfigEntry, code: str) -> str | None:
    parcels = {p["barcode"]: p for p in entry.runtime_data.coordinator.data}
    return parcels[code]["contents"]


async def test_a_parcel_has_no_contents_without_a_stored_value(hass):
    entry = await _setup(hass, [ACTIVE_CODE])
    assert _contents(entry, ACTIVE_CODE) is None


async def test_update_contents_sets_replaces_and_clears(hass):
    entry = await _setup(hass, [ACTIVE_CODE])

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": " Running  shoes "},
    )
    assert _contents(entry, ACTIVE_CODE) == "Running shoes"

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": "Winter socks"},
    )
    assert _contents(entry, ACTIVE_CODE) == "Winter socks"

    await _call(
        hass, "update_contents", {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": "  "}
    )
    assert _contents(entry, ACTIVE_CODE) is None


async def test_update_contents_without_text_clears(hass):
    entry = await _setup(hass, [ACTIVE_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": "Running shoes"},
    )

    await _call(hass, "update_contents", {CONF_TRACKING_CODE: ACTIVE_CODE})

    assert _contents(entry, ACTIVE_CODE) is None


async def test_update_contents_normalizes_the_code(hass):
    entry = await _setup(hass, [ACTIVE_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: "budbee-999 999", "contents": "Running shoes"},
    )
    assert _contents(entry, ACTIVE_CODE) == "Running shoes"


async def test_update_contents_works_for_a_code_that_is_not_tracked(hass):
    entry = await _setup(hass, [ACTIVE_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: UNTRACKED, "contents": "Running shoes"},
    )

    assert entry.runtime_data.coordinator.contents_store.get(UNTRACKED) == (
        "Running shoes"
    )
    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: ACTIVE_CODE}]


async def test_update_contents_never_polls_and_notifies_once_per_change(hass):
    entry = await _setup(hass, [ACTIVE_CODE])
    coordinator = entry.runtime_data.coordinator
    data = {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": "Running shoes"}
    with (
        patch(f"{REFRESH}.async_request_refresh", new=AsyncMock()) as refresh,
        patch(f"{CLIENT}.async_get_parcel", new=AsyncMock()) as fetch,
        patch.object(
            coordinator,
            "async_update_listeners",
            wraps=coordinator.async_update_listeners,
        ) as listeners,
    ):
        await hass.services.async_call(DOMAIN, "update_contents", data, blocking=True)
        assert listeners.call_count == 1
        await hass.services.async_call(DOMAIN, "update_contents", data, blocking=True)
        assert listeners.call_count == 1
        await hass.services.async_call(
            DOMAIN, "update_contents", {CONF_TRACKING_CODE: UNTRACKED}, blocking=True
        )
        assert listeners.call_count == 1
        await hass.services.async_call(
            DOMAIN, "update_contents", {CONF_TRACKING_CODE: ACTIVE_CODE}, blocking=True
        )
        assert listeners.call_count == 2
    refresh.assert_not_called()
    fetch.assert_not_called()
    assert _contents(entry, ACTIVE_CODE) is None


async def test_update_contents_rejects_an_empty_code(hass):
    await _setup(hass)
    with pytest.raises(ServiceValidationError):
        await _call(hass, "update_contents", {CONF_TRACKING_CODE: ""})


async def test_update_contents_needs_a_loaded_entry(hass):
    entry = await _setup(hass)
    entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)
    with pytest.raises(ServiceValidationError):
        await _call(
            hass,
            "update_contents",
            {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": "Running shoes"},
        )


async def test_track_parcel_stores_contents_for_a_new_code(hass):
    entry = await _setup(hass)
    await _call(
        hass,
        "track_parcel",
        {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": "Running shoes"},
    )

    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: ACTIVE_CODE}]
    assert _contents(entry, ACTIVE_CODE) == "Running shoes"


async def test_track_parcel_without_contents_is_unchanged(hass):
    entry = await _setup(hass)
    await _call(hass, "track_parcel", {CONF_TRACKING_CODE: ACTIVE_CODE})

    assert entry.runtime_data.coordinator.contents_store.get(ACTIVE_CODE) is None
    assert _contents(entry, ACTIVE_CODE) is None


async def test_track_parcel_replaces_and_clears_contents_of_a_tracked_code(hass):
    entry = await _setup(hass, [ACTIVE_CODE])
    track = {CONF_TRACKING_CODE: ACTIVE_CODE}

    await _call(hass, "track_parcel", {**track, "contents": "Running shoes"})
    assert _contents(entry, ACTIVE_CODE) == "Running shoes"

    await _call(hass, "track_parcel", {**track, "contents": "Winter socks"})
    assert _contents(entry, ACTIVE_CODE) == "Winter socks"

    await _call(hass, "track_parcel", {**track, "contents": ""})
    assert _contents(entry, ACTIVE_CODE) is None
    assert entry.options[CONF_PARCELS] == [{CONF_TRACKING_CODE: ACTIVE_CODE}]


async def test_track_parcel_contents_change_never_polls(hass):
    entry = await _setup(hass, [ACTIVE_CODE])
    coordinator = entry.runtime_data.coordinator
    data = {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": "Running shoes"}
    with (
        patch(f"{REFRESH}.async_request_refresh", new=AsyncMock()) as refresh,
        patch(f"{CLIENT}.async_get_parcel", new=AsyncMock()) as fetch,
        patch.object(
            coordinator,
            "async_update_listeners",
            wraps=coordinator.async_update_listeners,
        ) as listeners,
    ):
        await hass.services.async_call(DOMAIN, "track_parcel", data, blocking=True)
        await hass.services.async_call(DOMAIN, "track_parcel", data, blocking=True)
        assert listeners.call_count == 1
    refresh.assert_not_called()
    fetch.assert_not_called()
    assert _contents(entry, ACTIVE_CODE) == "Running shoes"


async def test_reapply_keeps_contents_of_a_parcel_without_a_barcode(hass):
    entry = await _setup(hass, [ACTIVE_CODE])
    coordinator = entry.runtime_data.coordinator

    def no_barcode(raw, **kwargs):
        return {**real_normalize(raw, **kwargs), "barcode": None}

    with patch(
        "custom_components.budbee.tracking.coordinator.normalize_parcel", no_barcode
    ):
        with patch(
            f"{CLIENT}.async_get_parcel", new=AsyncMock(return_value=box_sample())
        ):
            await coordinator.async_refresh()
        await hass.services.async_call(
            DOMAIN,
            "update_contents",
            {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": "Running shoes"},
            blocking=True,
        )
        assert coordinator.data[0]["barcode"] is None
        assert coordinator.data[0]["contents"] == "Running shoes"
        with patch(
            f"{CLIENT}.async_get_parcel", new=AsyncMock(return_value=box_sample())
        ):
            await coordinator.async_refresh()
        assert coordinator.data[0]["contents"] == "Running shoes"


async def test_reapply_keeps_contents_when_the_barcode_differs_from_the_code(hass):
    entry = await _setup(hass, [ACTIVE_CODE])
    coordinator = entry.runtime_data.coordinator
    with patch(
        "custom_components.budbee.tracking.coordinator.normalize_parcel",
        lambda raw, **kwargs: {**real_normalize(raw, **kwargs), "barcode": "OTHER-1"},
    ):
        with patch(
            f"{CLIENT}.async_get_parcel", new=AsyncMock(return_value=box_sample())
        ):
            await coordinator.async_refresh()
        await hass.services.async_call(
            DOMAIN,
            "update_contents",
            {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": "Running shoes"},
            blocking=True,
        )
    assert coordinator.data[0]["barcode"] == "OTHER-1"
    assert coordinator.data[0]["contents"] == "Running shoes"


async def test_reapply_reaches_delivered_parcels(hass):
    entry = await _setup(hass, [DELIVERED_CODE])
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            "delivered_filter_type": "parcels",
            "delivered_filter_amount": 100,
        },
    )
    coordinator = entry.runtime_data.coordinator
    with patch(
        f"{CLIENT}.async_get_parcel",
        new=AsyncMock(return_value=collected_sample()),
    ):
        await coordinator.async_refresh()
    assert coordinator.delivered
    await hass.services.async_call(
        DOMAIN,
        "update_contents",
        {CONF_TRACKING_CODE: DELIVERED_CODE, "contents": "Running shoes"},
        blocking=True,
    )
    assert coordinator.delivered[0]["contents"] == "Running shoes"
    await hass.services.async_call(
        DOMAIN, "update_contents", {CONF_TRACKING_CODE: DELIVERED_CODE}, blocking=True
    )
    assert coordinator.delivered[0]["contents"] is None


async def test_untrack_parcel_drops_the_contents(hass):
    entry = await _setup(hass, [ACTIVE_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": "Running shoes"},
    )

    await _call(hass, "untrack_parcel", {CONF_TRACKING_CODE: ACTIVE_CODE})

    assert entry.runtime_data.coordinator.contents_store.get(ACTIVE_CODE) is None
    assert entry.options[CONF_PARCELS] == []


async def test_a_stored_value_survives_a_restart_of_the_entry(hass, hass_storage):
    entry = await _setup(hass, [ACTIVE_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": "Running shoes"},
    )
    await entry.runtime_data.coordinator.contents_store._store.async_save(
        entry.runtime_data.coordinator.contents_store._data_to_save()
    )

    assert await hass.config_entries.async_unload(entry.entry_id)
    with patch(f"{CLIENT}.async_get_parcel", new=AsyncMock(return_value=box_sample())):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert _contents(entry, ACTIVE_CODE) == "Running shoes"


async def test_removing_the_entry_removes_its_store(hass, hass_storage):
    entry = await _setup(hass, [ACTIVE_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": "Running shoes"},
    )
    store = entry.runtime_data.coordinator.contents_store
    await store._store.async_save(store._data_to_save())
    key = STORE_KEY % entry.entry_id
    assert key in hass_storage

    await hass.config_entries.async_remove(entry.entry_id)
    await hass.async_block_till_done()

    assert key not in hass_storage


async def test_a_contents_change_alone_fires_no_event(hass):
    await _setup(hass, [ACTIVE_CODE])
    events = []
    for name in ("status_changed", "registered", "delivered", "delivery_time_changed"):
        hass.bus.async_listen(f"{DOMAIN}_parcel_{name}", events.append)

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": "Running shoes"},
    )

    assert events == []


async def test_untrack_parcel_works_when_the_entry_is_not_loaded(hass):
    entry = await _setup(hass, [ACTIVE_CODE])
    entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)

    await _call(hass, "untrack_parcel", {CONF_TRACKING_CODE: ACTIVE_CODE})

    assert entry.options[CONF_PARCELS] == []


async def test_untrack_while_not_loaded_forgets_the_contents(hass, hass_storage):
    entry = await _setup(hass, [ACTIVE_CODE])
    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": "Running shoes"},
    )
    store = entry.runtime_data.coordinator.contents_store
    await store._store.async_save(store._data_to_save())
    key = STORE_KEY % entry.entry_id
    assert hass_storage[key]["data"]["by_code"]
    entry.mock_state(hass, ConfigEntryState.SETUP_RETRY)

    await _call(hass, "untrack_parcel", {CONF_TRACKING_CODE: ACTIVE_CODE})

    assert entry.options[CONF_PARCELS] == []
    assert hass_storage[key]["data"]["by_code"] == {}

    entry.mock_state(hass, ConfigEntryState.LOADED)
    assert await hass.config_entries.async_unload(entry.entry_id)
    with patch(f"{CLIENT}.async_get_parcel", new=AsyncMock(return_value=box_sample())):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    await _call(hass, "track_parcel", {CONF_TRACKING_CODE: ACTIVE_CODE})
    assert _contents(entry, ACTIVE_CODE) is None


async def test_reapply_reaches_outgoing_and_delivered_outgoing_parcels(hass):
    entry = await _setup(hass, [ACTIVE_CODE, UNTRACKED])
    hass.config_entries.async_update_entry(
        entry,
        options={
            **entry.options,
            "delivered_filter_type": "parcels",
            "delivered_filter_amount": 100,
        },
    )
    coordinator = entry.runtime_data.coordinator

    def fetch(code):
        sample = outgoing_sample(code)
        if code == UNTRACKED:
            sample["status"] = "PickedUp"
        return sample

    with patch(f"{CLIENT}.async_get_parcel", new=AsyncMock(side_effect=fetch)):
        await coordinator.async_refresh()
    assert coordinator.outgoing
    assert coordinator.delivered_outgoing

    for code in (ACTIVE_CODE, UNTRACKED):
        await hass.services.async_call(
            DOMAIN,
            "update_contents",
            {CONF_TRACKING_CODE: code, "contents": f"Gift for {code}"},
            blocking=True,
        )
    assert coordinator.outgoing[0]["contents"] == f"Gift for {ACTIVE_CODE}"
    assert coordinator.delivered_outgoing[0]["contents"] == f"Gift for {UNTRACKED}"


async def _setup_account(hass, tokens: list[str]) -> MockConfigEntry:
    entry = MockConfigEntry(
        domain=DOMAIN,
        title="Budbee account",
        unique_id="consumer-1",
        data={CONF_SOURCE: SOURCE_ACCOUNT, CONF_PHONE: "+31600001234", CONF_JWT: "t"},
        minor_version=2,
    )
    entry.add_to_hass(hass)
    with (
        patch.object(BudbeeAccountClient, "async_check", AsyncMock()),
        patch.object(
            BudbeeAccountClient,
            "async_orders",
            AsyncMock(return_value=([{"orderToken": t} for t in tokens], [])),
        ),
        patch(
            f"{CLIENT}.async_get_parcel",
            new=AsyncMock(side_effect=lambda code: box_sample(code)),
        ),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()
    return entry


async def test_update_contents_works_on_an_account_parcel(hass):
    account = await _setup_account(hass, [ACTIVE_CODE])
    await _call(
        hass, "update_contents", {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": "Shoes"}
    )
    assert _contents(account, ACTIVE_CODE) == "Shoes"


async def test_update_contents_finds_the_entry_that_lists_the_code(hass):
    hub = await _setup(hass, [DELIVERED_CODE])
    account = await _setup_account(hass, [ACTIVE_CODE])

    await _call(
        hass, "update_contents", {CONF_TRACKING_CODE: ACTIVE_CODE, "contents": "Shoes"}
    )

    assert _contents(account, ACTIVE_CODE) == "Shoes"
    assert hub.runtime_data.coordinator.contents_store.get(ACTIVE_CODE) is None


async def test_update_contents_asks_for_an_entry_when_none_lists_the_code(hass):
    hub = await _setup(hass, [DELIVERED_CODE])
    await _setup_account(hass, [ACTIVE_CODE])

    with pytest.raises(ServiceValidationError) as err:
        await _call(
            hass, "update_contents", {CONF_TRACKING_CODE: UNTRACKED, "contents": "x"}
        )
    assert err.value.translation_key == "update_contents_entry_required"

    await _call(
        hass,
        "update_contents",
        {
            CONF_TRACKING_CODE: UNTRACKED,
            "contents": "x",
            "config_entry_id": hub.entry_id,
        },
    )
    assert hub.runtime_data.coordinator.contents_store.get(UNTRACKED) == "x"

    with pytest.raises(ServiceValidationError):
        await _call(
            hass,
            "update_contents",
            {CONF_TRACKING_CODE: UNTRACKED, "contents": "x", "config_entry_id": "nope"},
        )


@pytest.mark.parametrize("service", ["track_parcel", "untrack_parcel"])
async def test_tracking_services_need_the_tracking_hub(hass, service):
    await _setup_account(hass, [ACTIVE_CODE])
    with pytest.raises(ServiceValidationError) as err:
        await _call(hass, service, {CONF_TRACKING_CODE: UNTRACKED})
    assert err.value.translation_key == "tracking_hub_required"


async def _assert_list_sensor_changes(hass, entry, code):
    entity_id = er.async_get(hass).async_get_entity_id(
        "sensor", DOMAIN, f"{entry.entry_id}_incoming_parcels"
    )
    changes = []
    async_track_state_change_event(hass, entity_id, changes.append)

    await _call(
        hass,
        "update_contents",
        {CONF_TRACKING_CODE: code, "contents": "Running shoes"},
    )

    assert len(changes) == 1
    assert changes[0].data["old_state"].attributes["parcels"][0]["contents"] is None
    assert (
        changes[0].data["new_state"].attributes["parcels"][0]["contents"]
        == "Running shoes"
    )


async def test_a_contents_change_reaches_the_list_sensor(hass):
    """The sensor publishes the parcel dicts themselves, so they must be new."""
    entry = await _setup(hass, [ACTIVE_CODE])
    await _assert_list_sensor_changes(hass, entry, ACTIVE_CODE)


async def test_a_contents_change_reaches_the_account_list_sensor(hass):
    entry = await _setup_account(hass, [ACTIVE_CODE])
    await _assert_list_sensor_changes(hass, entry, ACTIVE_CODE)
