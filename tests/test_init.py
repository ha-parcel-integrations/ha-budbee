"""Tests for Budbee setup and unload."""

from unittest.mock import AsyncMock, patch

from homeassistant.config_entries import ConfigEntryState
from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.budbee import async_migrate_entry
from custom_components.budbee.account.client import BudbeeAccountClient, BudbeeAuthError
from custom_components.budbee.const import (
    CONF_JWT,
    CONF_PARCELS,
    CONF_PHONE,
    CONF_SOURCE,
    CONF_TRACKING_CODE,
    DOMAIN,
    SOURCE_ACCOUNT,
    SOURCE_TRACKING,
)
from custom_components.budbee.tracking.api import BudbeeApiError

from .payloads import ACTIVE_CODE, delivery_sample as _sample

OTHER_CODE = "BUDBEE222222"


async def test_setup_and_unload(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        options={CONF_PARCELS: [{CONF_TRACKING_CODE: ACTIVE_CODE}]},
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.budbee.tracking.api.BudbeeApiClient.async_get_parcel",
        new=AsyncMock(return_value=_sample(ACTIVE_CODE)),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED

    # The active parcel produced a per-parcel sensor and the summary sensor.
    incoming = hass.states.get("sensor.budbee_incoming_parcels")
    assert incoming is not None
    assert incoming.state == "1"

    # Services registered on setup...
    assert hass.services.has_service(DOMAIN, "track_parcel")

    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is ConfigEntryState.NOT_LOADED

    # ...and removed on unload (single-instance integration).
    assert not hass.services.has_service(DOMAIN, "track_parcel")


async def test_setup_retries_when_first_refresh_fails(hass):
    """When the first data fetch fails, setup retries from the entry itself.

    The first refresh runs in __init__.py before platforms are forwarded, so a
    failure raises ConfigEntryNotReady from the entry setup (SETUP_RETRY) rather
    than — too late — from a forwarded platform.
    """
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        options={CONF_PARCELS: [{CONF_TRACKING_CODE: ACTIVE_CODE}]},
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.budbee.tracking.api.BudbeeApiClient.async_get_parcel",
        new=AsyncMock(side_effect=BudbeeApiError("Budbee unreachable")),
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_RETRY


async def test_per_parcel_sensor_spawn_and_remove(hass):
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        options={CONF_PARCELS: [{CONF_TRACKING_CODE: ACTIVE_CODE}]},
    )
    entry.add_to_hass(hass)

    mock = AsyncMock(return_value=_sample(ACTIVE_CODE))
    with patch(
        "custom_components.budbee.tracking.api.BudbeeApiClient.async_get_parcel",
        new=mock,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        registry = er.async_get(hass)
        assert registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_{ACTIVE_CODE}"
        )

        # The next poll returns a different tracking code: the summary sensor
        # spawns a new per-parcel sensor and removes the stale one.
        mock.return_value = _sample(OTHER_CODE)
        await entry.runtime_data.coordinator.async_request_refresh()
        await hass.async_block_till_done()

        assert registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_{OTHER_CODE}"
        )
        assert (
            registry.async_get_entity_id(
                "sensor", DOMAIN, f"{entry.entry_id}_{ACTIVE_CODE}"
            )
            is None
        )


async def test_pickup_sensors_register_and_survive_the_stale_sweep(hass):
    """Both pickup sensors exist and a restored awaiting_pickup is not swept."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        options={CONF_PARCELS: [{CONF_TRACKING_CODE: ACTIVE_CODE}]},
    )
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    registry.async_get_or_create(
        "sensor",
        DOMAIN,
        f"{entry.entry_id}_awaiting_pickup",
        config_entry=entry,
    )

    mock = AsyncMock(return_value=_sample(ACTIVE_CODE))
    with patch(
        "custom_components.budbee.tracking.api.BudbeeApiClient.async_get_parcel",
        new=mock,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    for suffix in ("awaiting_pickup", "en_route_to_pickup_point"):
        assert registry.async_get_entity_id(
            "sensor", DOMAIN, f"{entry.entry_id}_{suffix}"
        )


async def test_options_update_applies_live_without_reload(hass):
    """Adding a parcel via options refreshes the coordinator immediately."""
    entry = MockConfigEntry(
        domain=DOMAIN,
        unique_id=DOMAIN,
        options={CONF_PARCELS: [{CONF_TRACKING_CODE: ACTIVE_CODE}]},
    )
    entry.add_to_hass(hass)

    mock = AsyncMock(return_value=_sample(ACTIVE_CODE))
    with patch(
        "custom_components.budbee.tracking.api.BudbeeApiClient.async_get_parcel",
        new=mock,
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

        mock.side_effect = lambda code: _sample(code)
        hass.config_entries.async_update_entry(
            entry,
            options={
                **entry.options,
                CONF_PARCELS: [
                    {CONF_TRACKING_CODE: ACTIVE_CODE},
                    {CONF_TRACKING_CODE: OTHER_CODE},
                ],
            },
        )
        await hass.async_block_till_done()

    incoming = hass.states.get("sensor.budbee_incoming_parcels")
    assert incoming.state == "2"


ACCOUNT_DATA = {CONF_SOURCE: SOURCE_ACCOUNT, CONF_PHONE: "+31600001234", CONF_JWT: "t"}


def _account_entry(data: dict | None = None) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Budbee account",
        unique_id="consumer-1",
        data=ACCOUNT_DATA if data is None else data,
        minor_version=2,
    )


def _inbox(active: list, inactive: list | None = None):
    return (
        patch.object(BudbeeAccountClient, "async_check", AsyncMock()),
        patch.object(
            BudbeeAccountClient,
            "async_orders",
            AsyncMock(return_value=(active, inactive or [])),
        ),
        patch(
            "custom_components.budbee.tracking.api.BudbeeApiClient.async_get_parcel",
            new=AsyncMock(side_effect=_sample),
        ),
    )


async def test_existing_hub_migrates_to_a_tracking_hub_with_its_parcels(hass):
    """A hub from before the account source keeps its codes and becomes the singleton."""
    parcels = [{CONF_TRACKING_CODE: ACTIVE_CODE}]
    entry = MockConfigEntry(
        domain=DOMAIN, unique_id=DOMAIN, data={}, options={CONF_PARCELS: parcels}
    )
    entry.add_to_hass(hass)

    with patch(
        "custom_components.budbee.tracking.api.BudbeeApiClient.async_get_parcel",
        new=AsyncMock(return_value=_sample(ACTIVE_CODE)),
    ):
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert entry.unique_id == f"{DOMAIN}_{SOURCE_TRACKING}"
    assert entry.minor_version == 2
    assert entry.options[CONF_PARCELS] == parcels
    assert CONF_SOURCE not in entry.data
    assert hass.states.get("sensor.budbee_incoming_parcels").state == "1"


async def test_migration_leaves_the_unique_id_when_a_hub_already_has_it(hass):
    MockConfigEntry(
        domain=DOMAIN, unique_id=f"{DOMAIN}_{SOURCE_TRACKING}", minor_version=2
    ).add_to_hass(hass)
    entry = MockConfigEntry(domain=DOMAIN, unique_id=DOMAIN, options={CONF_PARCELS: []})
    entry.add_to_hass(hass)

    assert await async_migrate_entry(hass, entry)
    assert entry.unique_id == DOMAIN
    assert entry.minor_version == 2


async def test_migration_refuses_a_newer_major_version(hass):
    entry = MockConfigEntry(domain=DOMAIN, version=2)
    entry.add_to_hass(hass)
    assert not await async_migrate_entry(hass, entry)


async def test_account_entry_sets_up_and_names_its_device(hass):
    entry = _account_entry()
    entry.add_to_hass(hass)

    check, orders, read = _inbox([{"orderToken": ACTIVE_CODE}])
    with check, orders, read:
        assert await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.budbee_account_incoming_parcels").state == "1"
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert [device.name for device in devices] == ["Budbee account"]
    # The tracking services are there, but refuse without a tracking hub.
    assert hass.services.has_service(DOMAIN, "track_parcel")

    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not hass.services.has_service(DOMAIN, "update_contents")


async def test_account_entry_without_a_token_asks_for_a_login(hass):
    entry = _account_entry({CONF_SOURCE: SOURCE_ACCOUNT, CONF_PHONE: "+31600001234"})
    entry.add_to_hass(hass)

    assert not await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]


async def test_rejected_token_on_setup_starts_reauth(hass):
    entry = _account_entry()
    entry.add_to_hass(hass)

    with patch.object(
        BudbeeAccountClient, "async_check", AsyncMock(side_effect=BudbeeAuthError)
    ):
        assert not await hass.config_entries.async_setup(entry.entry_id)
        await hass.async_block_till_done()

    assert entry.state is ConfigEntryState.SETUP_ERROR
    flows = hass.config_entries.flow.async_progress_by_handler(DOMAIN)
    assert [flow["context"]["source"] for flow in flows] == ["reauth"]


async def test_unloading_one_entry_keeps_the_services_for_the_other(hass):
    hub = MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_{SOURCE_TRACKING}",
        options={CONF_PARCELS: []},
        minor_version=2,
    )
    hub.add_to_hass(hass)
    account = _account_entry()
    account.add_to_hass(hass)

    check, orders, read = _inbox([])
    with check, orders, read:
        assert await hass.config_entries.async_setup(hub.entry_id)
        await hass.async_block_till_done()
        assert account.state is ConfigEntryState.LOADED

        assert await hass.config_entries.async_unload(account.entry_id)
    assert hass.services.has_service(DOMAIN, "track_parcel")
    assert hub.state is ConfigEntryState.LOADED

    assert await hass.config_entries.async_unload(hub.entry_id)
    assert not hass.services.has_service(DOMAIN, "track_parcel")
