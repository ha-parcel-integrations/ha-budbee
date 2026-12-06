"""Tests for the Budbee config and options flow."""

from unittest.mock import AsyncMock, patch

import aiohttp
from homeassistant.config_entries import SOURCE_REAUTH
from homeassistant.data_entry_flow import FlowResultType
import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.budbee.account.client import (
    BudbeeAccountClient,
    BudbeeInvalidCodeError,
    BudbeeInvalidPhoneError,
)
from custom_components.budbee.config_flow import (
    ACCOUNT_TITLE,
    normalize_phone,
    normalize_tracking_code,
    phone_error,
    valid_tracking_code,
)
from custom_components.budbee.const import (
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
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

PHONE = "+31600001234"
CONSUMER_ID = "consumer-1"
LOGIN = {"jwt": "test-token", "consumerId": CONSUMER_ID}


def test_normalize_tracking_code_strips_and_uppercases():
    assert normalize_tracking_code("budbee 123-456") == "BUDBEE123456"
    assert normalize_tracking_code("") == ""
    assert normalize_tracking_code(None) == ""


def test_valid_tracking_code_accepts_any_nonempty():
    assert valid_tracking_code("BUDBEE123456")
    assert valid_tracking_code("ABC")
    assert not valid_tracking_code("")


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("+31 6 0000 1234", PHONE),
        ("0031 (6) 0000-1234", PHONE),
        ("06 0000 1234", "0600001234"),
        ("", ""),
    ],
)
def test_normalize_phone(value, expected):
    assert normalize_phone(value) == expected


def test_phone_error_asks_for_the_country_code():
    assert phone_error(PHONE) is None
    assert phone_error("0600001234") == "phone_country_code"
    assert phone_error("") == "phone_country_code"
    assert phone_error("+31") == "invalid_phone"
    assert phone_error("+31abc") == "invalid_phone"


def test_account_title_carries_no_part_of_the_number():
    assert ACCOUNT_TITLE == "Budbee account"
    assert "1234" not in ACCOUNT_TITLE


async def _start(hass):
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": "user"}
    )
    assert result["type"] is FlowResultType.MENU
    assert result["menu_options"] == [SOURCE_ACCOUNT, SOURCE_TRACKING]
    return result


async def test_tracking_creates_the_hub_without_input(hass):
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": SOURCE_TRACKING}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Budbee"
    assert result["data"] == {CONF_SOURCE: SOURCE_TRACKING}
    assert result["options"][CONF_PARCELS] == []
    assert result["result"].unique_id == f"{DOMAIN}_{SOURCE_TRACKING}"


async def test_second_tracking_hub_refused(hass):
    MockConfigEntry(
        domain=DOMAIN, unique_id=f"{DOMAIN}_{SOURCE_TRACKING}", minor_version=2
    ).add_to_hass(hass)
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": SOURCE_TRACKING}
    )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


async def _to_code_step(hass):
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": SOURCE_ACCOUNT}
    )
    assert result["step_id"] == SOURCE_ACCOUNT
    with patch.object(BudbeeAccountClient, "async_start_login", AsyncMock()) as start:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PHONE: "0031 6 0000 1234"}
        )
    start.assert_awaited_once_with(PHONE)
    assert result["step_id"] == "code"
    assert result["description_placeholders"] == {"phone_end": "1234"}
    return result


async def test_account_flow_creates_the_entry(hass):
    result = await _to_code_step(hass)
    with patch.object(
        BudbeeAccountClient, "async_complete_login", AsyncMock(return_value=LOGIN)
    ) as complete:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"code": " 0123 "}
        )
    complete.assert_awaited_once_with(PHONE, "0123")
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert result["title"] == "Budbee account"
    assert result["data"] == {
        CONF_SOURCE: SOURCE_ACCOUNT,
        CONF_PHONE: PHONE,
        CONF_JWT: "test-token",
    }
    assert CONF_PARCELS not in result["options"]
    assert result["result"].unique_id == CONSUMER_ID


@pytest.mark.parametrize(
    ("phone", "error"),
    [("06 0000 1234", "phone_country_code"), ("+31 6", "invalid_phone")],
)
async def test_account_rejects_a_number_before_calling_budbee(hass, phone, error):
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": SOURCE_ACCOUNT}
    )
    with patch.object(BudbeeAccountClient, "async_start_login", AsyncMock()) as start:
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PHONE: phone}
        )
    start.assert_not_awaited()
    assert result["step_id"] == SOURCE_ACCOUNT
    assert result["errors"] == {"base": error}


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        (BudbeeInvalidPhoneError, "invalid_phone"),
        (BudbeeApiError("HTTP 500"), "cannot_connect"),
        (aiohttp.ClientError, "cannot_connect"),
    ],
)
async def test_account_start_errors(hass, side_effect, error):
    result = await _start(hass)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"next_step_id": SOURCE_ACCOUNT}
    )
    with patch.object(
        BudbeeAccountClient,
        "async_start_login",
        AsyncMock(side_effect=side_effect),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {CONF_PHONE: PHONE}
        )
    assert result["step_id"] == SOURCE_ACCOUNT
    assert result["errors"] == {"base": error}


@pytest.mark.parametrize(
    ("side_effect", "error"),
    [
        (BudbeeInvalidCodeError, "invalid_code"),
        (aiohttp.ClientError, "cannot_connect"),
    ],
)
async def test_wrong_code_stays_on_the_code_step(hass, side_effect, error):
    result = await _to_code_step(hass)
    with patch.object(
        BudbeeAccountClient,
        "async_complete_login",
        AsyncMock(side_effect=side_effect),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"code": "9999"}
        )
    assert result["step_id"] == "code"
    assert result["errors"] == {"base": error}


async def test_duplicate_account_aborts(hass):
    MockConfigEntry(
        domain=DOMAIN,
        unique_id=CONSUMER_ID,
        data={CONF_SOURCE: SOURCE_ACCOUNT},
        minor_version=2,
    ).add_to_hass(hass)
    result = await _to_code_step(hass)
    with patch.object(
        BudbeeAccountClient, "async_complete_login", AsyncMock(return_value=LOGIN)
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"code": "0123"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "already_configured"


def _account_entry() -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Budbee account",
        unique_id=CONSUMER_ID,
        data={CONF_SOURCE: SOURCE_ACCOUNT, CONF_PHONE: PHONE, CONF_JWT: "old-token"},
        minor_version=2,
    )


async def _reauth_to_code(hass, entry):
    result = await entry.start_reauth_flow(hass)
    assert result["step_id"] == "reauth_confirm"
    assert result["description_placeholders"]["phone_end"] == "1234"
    with patch.object(BudbeeAccountClient, "async_start_login", AsyncMock()) as start:
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    start.assert_awaited_once_with(PHONE)
    assert result["step_id"] == "code"
    return result


async def test_reauth_stores_the_new_token(hass):
    entry = _account_entry()
    entry.add_to_hass(hass)
    result = await _reauth_to_code(hass, entry)
    with (
        patch.object(
            BudbeeAccountClient,
            "async_complete_login",
            AsyncMock(return_value={**LOGIN, "jwt": "new-token"}),
        ),
        patch("custom_components.budbee.async_setup_entry", return_value=True),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"code": "0123"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "reauth_successful"
    assert entry.data[CONF_JWT] == "new-token"
    assert entry.data[CONF_PHONE] == PHONE


async def test_reauth_refuses_another_account(hass):
    entry = _account_entry()
    entry.add_to_hass(hass)
    result = await _reauth_to_code(hass, entry)
    with patch.object(
        BudbeeAccountClient,
        "async_complete_login",
        AsyncMock(return_value={**LOGIN, "consumerId": "someone-else"}),
    ):
        result = await hass.config_entries.flow.async_configure(
            result["flow_id"], {"code": "0123"}
        )
    assert result["type"] is FlowResultType.ABORT
    assert result["reason"] == "wrong_account"
    assert entry.data[CONF_JWT] == "old-token"


async def test_reauth_send_failure_shows_an_error(hass):
    entry = _account_entry()
    entry.add_to_hass(hass)
    result = await hass.config_entries.flow.async_init(
        DOMAIN,
        context={"source": SOURCE_REAUTH, "entry_id": entry.entry_id},
        data=entry.data,
    )
    with patch.object(
        BudbeeAccountClient,
        "async_start_login",
        AsyncMock(side_effect=aiohttp.ClientError),
    ):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {})
    assert result["step_id"] == "reauth_confirm"
    assert result["errors"] == {"base": "cannot_connect"}


def _hub(parcels: list[dict]) -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        unique_id=f"{DOMAIN}_{SOURCE_TRACKING}",
        options={CONF_PARCELS: parcels},
        minor_version=2,
    )


async def _open_options_step(hass, entry, step_id: str):
    """Start the options flow and select one of its two top-level routes."""
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["type"] == "menu"
    assert result["menu_options"] == ["parcels", "settings"]
    return await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": step_id}
    )


async def test_options_parcel_list_can_be_cleared(hass):
    """A submitted empty list removes the final manually tracked parcel."""
    entry = _hub([{CONF_TRACKING_CODE: "EXAMPLE111111"}])
    entry.add_to_hass(hass)
    result = await _open_options_step(hass, entry, "parcels")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"tracking_codes": []}
    )
    assert result["type"] == "create_entry"
    assert result["data"][CONF_PARCELS] == []


async def test_options_settings_preserve_parcel_list(hass):
    """Saving settings must never replace the manually tracked parcel list."""
    parcels = [{CONF_TRACKING_CODE: "EXAMPLE111111"}]
    entry = _hub(parcels)
    entry.add_to_hass(hass)
    result = await _open_options_step(hass, entry, "settings")
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_DELIVERED_FILTER_TYPE: "days", CONF_DELIVERED_FILTER_AMOUNT: 7},
    )
    assert result["type"] == "create_entry"
    assert result["data"][CONF_PARCELS] == parcels


async def test_account_options_offer_settings_only(hass):
    entry = _account_entry()
    entry.add_to_hass(hass)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert result["menu_options"] == ["settings"]
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"next_step_id": "settings"}
    )
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {CONF_DELIVERED_FILTER_TYPE: "parcels", CONF_DELIVERED_FILTER_AMOUNT: 3},
    )
    assert result["type"] == "create_entry"
    assert result["data"] == {
        CONF_DELIVERED_FILTER_TYPE: "parcels",
        CONF_DELIVERED_FILTER_AMOUNT: 3,
    }
