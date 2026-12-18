"""Budbee parcel tracker custom component for Home Assistant."""

from __future__ import annotations

from dataclasses import dataclass
import logging

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.aiohttp_client import async_get_clientsession

from .account.client import BudbeeAccountClient, app_locale
from .account.coordinator import BudbeeAccountCoordinator
from .const import (
    CONF_JWT,
    CONF_SOURCE,
    DOMAIN,
    PLATFORMS,
    SOURCE_ACCOUNT,
    SOURCE_TRACKING,
)
from .contents import ContentsStore
from .services import async_setup_services, async_unload_services
from .tracking.api import BudbeeApiClient
from .tracking.coordinator import BudbeeCoordinator

_LOGGER = logging.getLogger(__name__)


@dataclass
class BudbeeData:
    """Runtime data attached to the Budbee config entry."""

    client: BudbeeApiClient
    coordinator: BudbeeCoordinator


type BudbeeConfigEntry = ConfigEntry[BudbeeData]


TRACKING_UNIQUE_ID = f"{DOMAIN}_{SOURCE_TRACKING}"


def entry_source(entry: ConfigEntry) -> str:
    """Return the entry's source; entries from before the account source are hubs."""
    return entry.data.get(CONF_SOURCE, SOURCE_TRACKING)


async def async_migrate_entry(hass: HomeAssistant, entry: ConfigEntry) -> bool:
    """Give a tracking hub from before the account source its fixed unique id.

    The hub stays a singleton through that id now that the manifest no longer
    limits the integration to one entry.
    """
    if entry.version > 1:
        return False
    if entry.minor_version < 2:
        unique_id = entry.unique_id
        if entry_source(entry) == SOURCE_TRACKING and not any(
            other.unique_id == TRACKING_UNIQUE_ID
            for other in hass.config_entries.async_entries(DOMAIN)
            if other.entry_id != entry.entry_id
        ):
            unique_id = TRACKING_UNIQUE_ID
        hass.config_entries.async_update_entry(
            entry, unique_id=unique_id, minor_version=2
        )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: BudbeeConfigEntry) -> bool:
    """Set up Budbee from a config entry."""
    session = async_get_clientsession(hass)
    client = BudbeeApiClient(session)
    coordinator: BudbeeCoordinator
    if entry_source(entry) == SOURCE_ACCOUNT:
        jwt = entry.data.get(CONF_JWT)
        if not jwt:
            raise ConfigEntryAuthFailed("No Budbee login stored")
        coordinator = BudbeeAccountCoordinator(
            hass,
            BudbeeAccountClient(
                session, jwt, app_locale(hass.config.language, hass.config.country)
            ),
            client,
            entry,
        )
    else:
        coordinator = BudbeeCoordinator(hass, client, entry)

    await coordinator.contents_store.async_load()

    # Fetch initial data here, before forwarding to platforms. Raising
    # ConfigEntryNotReady from a forwarded platform is too late for HA to catch
    # cleanly (it logs a warning and half-sets-up the entry); doing the first
    # refresh here lets a transient failure fail the whole entry so HA retries
    # it with backoff.
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = BudbeeData(client=client, coordinator=coordinator)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    # Apply option changes (added/removed parcels) live via a coordinator
    # refresh — no reload — so per-parcel sensors appear and disappear
    # immediately. The update listener does NOT reload, so it does not trip
    # the config-entry-listener deprecation. This is also the resume path
    # after polling fully suspended: adding a parcel back triggers this
    # refresh, which recomputes the tier and re-arms scheduling.
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    async_setup_services(hass)

    return True


async def _async_options_updated(hass: HomeAssistant, entry: BudbeeConfigEntry) -> None:
    """Apply changed options by refreshing the coordinator."""
    await entry.runtime_data.coordinator.async_request_refresh()


async def async_unload_entry(hass: HomeAssistant, entry: BudbeeConfigEntry) -> bool:
    """Unload the Budbee config entry."""
    if not await hass.config_entries.async_unload_platforms(entry, PLATFORMS):
        return False
    # The services stay while any other entry is still loaded.
    if not any(
        other.entry_id != entry.entry_id and other.state is ConfigEntryState.LOADED
        for other in hass.config_entries.async_entries(DOMAIN)
    ):
        async_unload_services(hass)
    return True


async def async_remove_entry(hass: HomeAssistant, entry: BudbeeConfigEntry) -> None:
    """Delete the contents the user set for the removed entry."""
    await ContentsStore(hass, entry.entry_id).async_remove()
