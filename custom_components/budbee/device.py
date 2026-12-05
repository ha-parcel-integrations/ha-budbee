"""The device every entity of this integration belongs to.

One place, because sensors, the button and the calendar must all land on the
*same* device entry. An account's device carries the entry title, so two
accounts never produce two indistinguishable devices.
"""

from __future__ import annotations

from homeassistant.config_entries import ConfigEntry
from homeassistant.helpers.device_registry import DeviceEntryType
from homeassistant.helpers.entity import DeviceInfo

from .const import CONF_SOURCE, DOMAIN, SOURCE_ACCOUNT

CONFIGURATION_URL = "https://budbee.com"

ATTRIBUTION = "Data provided by Budbee"


def build_device_info(entry: ConfigEntry) -> DeviceInfo:
    """Return the DeviceInfo shared by every entity of this hub."""
    return DeviceInfo(
        identifiers={(DOMAIN, entry.entry_id)},
        name=entry.title if entry.data.get(CONF_SOURCE) == SOURCE_ACCOUNT else "Budbee",
        manufacturer="Budbee",
        entry_type=DeviceEntryType.SERVICE,
        configuration_url=CONFIGURATION_URL,
    )
