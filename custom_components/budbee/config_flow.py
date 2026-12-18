"""Config flow for the Budbee parcel tracker integration.

Two sources, picked from a menu: a tracking hub (codes the user enters, no
credential) and an account (phone number plus an SMS code, whose inbox feeds
the parcels). Only the account can need a reauth.
"""

from __future__ import annotations

from collections.abc import Mapping
import logging
import re
from typing import Any

import aiohttp
from homeassistant.config_entries import (
    SOURCE_REAUTH,
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.core import callback
from homeassistant.helpers import selector
from homeassistant.helpers.aiohttp_client import async_get_clientsession
import voluptuous as vol

from .account.client import (
    BudbeeAccountClient,
    BudbeeInvalidCodeError,
    BudbeeInvalidPhoneError,
    app_locale,
)
from .const import (
    CONF_DELIVERED_FILTER_AMOUNT,
    CONF_DELIVERED_FILTER_TYPE,
    CONF_JWT,
    CONF_PARCELS,
    CONF_PHONE,
    CONF_SOURCE,
    CONF_TRACKING_CODE,
    DEFAULT_DELIVERED_FILTER_AMOUNT,
    DEFAULT_DELIVERED_FILTER_TYPE,
    DOMAIN,
    SOURCE_ACCOUNT,
    SOURCE_TRACKING,
)
from .tracking.api import BudbeeApiError

_LOGGER = logging.getLogger(__name__)

CONF_CODE = "code"

_PHONE_SCHEMA = vol.Schema(
    {
        vol.Required(CONF_PHONE): selector.TextSelector(
            selector.TextSelectorConfig(type=selector.TextSelectorType.TEL)
        )
    }
)
# Text, not a number, so a code with a leading zero survives.
_CODE_SCHEMA = vol.Schema({vol.Required(CONF_CODE): selector.TextSelector()})

# E.164 allows at most 15 digits after the country code's plus sign.
_E164 = re.compile(r"\+[1-9]\d{6,14}")


def normalize_phone(value: str) -> str:
    """Return the number as ``+`` and digits, turning a leading ``00`` into ``+``."""
    text = re.sub(r"[\s\-().]", "", value or "")
    if text.startswith("00"):
        text = "+" + text[2:]
    return text


def phone_error(phone: str) -> str | None:
    """Return the form error for a normalised number, or ``None`` when valid.

    Budbee wants the number with its country code, and there is no reliable
    way to guess the country of a national number such as ``06…``.
    """
    if not phone.startswith("+"):
        return "phone_country_code"
    if not _E164.fullmatch(phone):
        return "invalid_phone"
    return None


# The device and every entity id are named after the title, so it carries no
# part of the phone number; a second account gets Home Assistant's own suffix.
ACCOUNT_TITLE = "Budbee account"


def normalize_tracking_code(value: str) -> str:
    """Return the tracking code upper-cased with separators stripped.

    Mirrors what a consumer site's own sanitiser does (uppercase, drop
    everything that is not ``A-Z0-9``), so codes pasted with spaces or dashes
    still work.
    """
    return re.sub(r"[^A-Z0-9]+", "", (value or "").upper())


def valid_tracking_code(value: str) -> bool:
    """Accept every non-empty code; a bad one simply reports "not found" on the next poll."""
    return bool(value)


def _current_parcels(entry: ConfigEntry) -> list[dict[str, str]]:
    """Return a mutable copy of the tracked parcels list."""
    return [dict(item) for item in entry.options.get(CONF_PARCELS, [])]


class BudbeeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Handle the UI-driven configuration flow for the Budbee integration."""

    VERSION = 1
    MINOR_VERSION = 2

    def __init__(self) -> None:
        """Initialise transient flow state."""
        self._phone = ""

    @staticmethod
    @callback
    def async_get_options_flow(
        config_entry: ConfigEntry,
    ) -> BudbeeOptionsFlowHandler:
        """Return the options flow handler."""
        return BudbeeOptionsFlowHandler()

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer the two sources."""
        return self.async_show_menu(
            step_id="user", menu_options=[SOURCE_ACCOUNT, SOURCE_TRACKING]
        )

    async def async_step_tracking(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Create the tracking hub — one per installation, no input needed.

        Tracking is keyed on the tracking code alone: Budbee's tracking page
        also asks for the e-mail address the order was placed with, but that
        only unmasks the recipient's own name, address and phone in the
        response — nothing a parcel sensor reads. Parcels are added afterwards
        via the options flow, the ``budbee.track_parcel`` service or a
        dashboard button. The fixed unique id keeps the hub a singleton while
        account entries stay one per Budbee account.
        """
        await self.async_set_unique_id(f"{DOMAIN}_{SOURCE_TRACKING}")
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title="Budbee",
            data={CONF_SOURCE: SOURCE_TRACKING},
            options={
                CONF_PARCELS: [],
                CONF_DELIVERED_FILTER_TYPE: DEFAULT_DELIVERED_FILTER_TYPE,
                CONF_DELIVERED_FILTER_AMOUNT: DEFAULT_DELIVERED_FILTER_AMOUNT,
            },
        )

    async def async_step_account(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 1: collect the phone number and have Budbee text a code."""
        errors: dict[str, str] = {}
        if user_input is not None:
            phone = normalize_phone(user_input[CONF_PHONE])
            if (error := phone_error(phone)) is not None or (
                error := await self._async_send_code(phone)
            ) is not None:
                errors["base"] = error
            else:
                self._phone = phone
                return await self.async_step_code()

        return self.async_show_form(
            step_id=SOURCE_ACCOUNT,
            data_schema=self.add_suggested_values_to_schema(
                _PHONE_SCHEMA, user_input or {}
            ),
            errors=errors,
        )

    def _account_client(self) -> BudbeeAccountClient:
        return BudbeeAccountClient(
            async_get_clientsession(self.hass),
            locale=app_locale(self.hass.config.language, self.hass.config.country),
        )

    async def _async_send_code(self, phone: str) -> str | None:
        """Ask Budbee for an SMS code; return a form error, or ``None``."""
        client = self._account_client()
        try:
            await client.async_start_login(phone)
        except BudbeeInvalidPhoneError:
            return "invalid_phone"
        except (BudbeeApiError, aiohttp.ClientError):
            return "cannot_connect"
        return None

    async def async_step_code(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Step 2: exchange the SMS code for the account token."""
        errors: dict[str, str] = {}
        if user_input is not None:
            client = self._account_client()
            try:
                login = await client.async_complete_login(
                    self._phone, str(user_input[CONF_CODE]).strip()
                )
            except BudbeeInvalidCodeError:
                errors["base"] = "invalid_code"
            except (BudbeeApiError, aiohttp.ClientError):
                errors["base"] = "cannot_connect"
            else:
                return await self._async_finish(login)

        return self.async_show_form(
            step_id="code",
            data_schema=_CODE_SCHEMA,
            errors=errors,
            description_placeholders={"phone_end": self._phone[-4:]},
        )

    async def _async_finish(self, login: dict[str, str]) -> ConfigFlowResult:
        """Create the account entry, or update the one being reauthenticated."""
        await self.async_set_unique_id(login["consumerId"])
        data = {
            CONF_SOURCE: SOURCE_ACCOUNT,
            CONF_PHONE: self._phone,
            CONF_JWT: login["jwt"],
        }
        if self.source == SOURCE_REAUTH:
            self._abort_if_unique_id_mismatch(reason="wrong_account")
            return self.async_update_reload_and_abort(
                self._get_reauth_entry(), data=data
            )
        self._abort_if_unique_id_configured()
        return self.async_create_entry(
            title=ACCOUNT_TITLE,
            data=data,
            options={
                CONF_DELIVERED_FILTER_TYPE: DEFAULT_DELIVERED_FILTER_TYPE,
                CONF_DELIVERED_FILTER_AMOUNT: DEFAULT_DELIVERED_FILTER_AMOUNT,
            },
        )

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        """Start reauth: Budbee no longer accepts the stored login."""
        self._phone = str(entry_data.get(CONF_PHONE, ""))
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Text a new code to the stored number."""
        errors: dict[str, str] = {}
        if user_input is not None:
            if (error := await self._async_send_code(self._phone)) is not None:
                errors["base"] = error
            else:
                return await self.async_step_code()

        return self.async_show_form(
            step_id="reauth_confirm",
            errors=errors,
            description_placeholders={"phone_end": self._phone[-4:]},
        )


class BudbeeOptionsFlowHandler(OptionsFlow):
    """Manage tracked parcels, history and polling in one sectioned form.

    Mirrors the other suite carriers' section layout, minus their ``history``
    section: Budbee publishes no event timeline, so there is nothing to opt in
    to (see ``const.py``). Changes apply live via HA's options-update listener
    (which refreshes the coordinator), so new/removed per-parcel sensors appear
    and disappear immediately.
    """

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Offer parcel management separately from integration settings.

        An account's parcels come from its inbox, so only a tracking hub gets
        the parcel list.
        """
        menu_options = ["settings"]
        if self.config_entry.data.get(CONF_SOURCE, SOURCE_TRACKING) == SOURCE_TRACKING:
            menu_options.insert(0, "parcels")
        return self.async_show_menu(step_id="init", menu_options=menu_options)

    async def async_step_parcels(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show and handle the complete tracked-code list."""
        errors: dict[str, str] = {}
        if user_input is not None:
            codes = list(
                dict.fromkeys(
                    normalize_tracking_code(code)
                    for code in user_input.get("tracking_codes", [])
                    if normalize_tracking_code(code)
                )
            )
            if any(not valid_tracking_code(code) for code in codes):
                errors["base"] = "invalid_tracking_code"
            else:
                return self.async_create_entry(
                    title="",
                    data={
                        **self.config_entry.options,
                        CONF_PARCELS: [{CONF_TRACKING_CODE: code} for code in codes],
                    },
                )

        current_codes = [
            parcel[CONF_TRACKING_CODE] for parcel in _current_parcels(self.config_entry)
        ]
        schema = vol.Schema(
            {
                vol.Optional("tracking_codes"): selector.TextSelector(
                    selector.TextSelectorConfig(multiple=True)
                )
            }
        )
        return self.async_show_form(
            step_id="parcels",
            data_schema=self.add_suggested_values_to_schema(
                schema, {"tracking_codes": current_codes}
            ),
            errors=errors,
        )

    async def async_step_settings(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        """Show and handle non-parcel integration settings."""
        if user_input is not None:
            return self.async_create_entry(
                title="",
                data={
                    **self.config_entry.options,
                    CONF_DELIVERED_FILTER_TYPE: user_input[CONF_DELIVERED_FILTER_TYPE],
                    CONF_DELIVERED_FILTER_AMOUNT: int(
                        user_input[CONF_DELIVERED_FILTER_AMOUNT]
                    ),
                },
            )

        current = self.config_entry.options
        return self.async_show_form(
            step_id="settings",
            data_schema=vol.Schema(
                {
                    vol.Required(
                        CONF_DELIVERED_FILTER_TYPE,
                        default=current.get(
                            CONF_DELIVERED_FILTER_TYPE, DEFAULT_DELIVERED_FILTER_TYPE
                        ),
                    ): selector.SelectSelector(
                        selector.SelectSelectorConfig(
                            options=["days", "parcels"],
                            translation_key=CONF_DELIVERED_FILTER_TYPE,
                            mode=selector.SelectSelectorMode.LIST,
                        )
                    ),
                    vol.Required(
                        CONF_DELIVERED_FILTER_AMOUNT,
                        default=current.get(
                            CONF_DELIVERED_FILTER_AMOUNT,
                            DEFAULT_DELIVERED_FILTER_AMOUNT,
                        ),
                    ): selector.NumberSelector(
                        selector.NumberSelectorConfig(
                            min=1, max=365, step=1, mode=selector.NumberSelectorMode.BOX
                        )
                    ),
                }
            ),
        )
