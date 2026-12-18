"""Budbee app account client: the SMS login and the order inbox.

The login returns a token without an expiry and there is no refresh, so the
token is used until Budbee stops accepting it. Budbee does not answer a bad
token on the inbox routes with an error: they return an empty list. Only
``/consumers/me`` tells a rejected token apart, which is why the coordinator
calls :meth:`BudbeeAccountClient.async_check` before trusting the inbox.
"""

from __future__ import annotations

import base64
import json
import logging
from typing import Any

import aiohttp

from ..const import (
    ACTIVE_ORDERS_URL,
    APP_HEADERS,
    APP_LOCALE,
    COMPLETE_LOGIN_URL,
    INACTIVE_ORDERS_URL,
    ME_URL,
    NEW_ISSUE_URL,
    START_LOGIN_URL,
)
from ..tracking.api import BudbeeApiError

_LOGGER = logging.getLogger(__name__)

_warned: set[str] = set()


def _warn_once(key: str, message: str, *args: Any) -> None:
    """Log ``message`` as a WARNING the first time ``key`` comes up."""
    if key in _warned:
        return
    _warned.add(key)
    _LOGGER.warning(message + "\n  Please report it: %s", *args, NEW_ISSUE_URL)  # noqa: G003


class BudbeeAuthError(Exception):
    """Raised when Budbee no longer accepts the stored token."""


class BudbeeInvalidPhoneError(Exception):
    """Raised when Budbee refuses to send a code to the phone number."""


class BudbeeInvalidCodeError(Exception):
    """Raised when Budbee does not accept the SMS code."""


def app_locale(language: str | None, country: str | None) -> str:
    """Return the app locale for Home Assistant's language and country.

    Budbee writes its inbox texts (and the SMS) in this locale, so a Swedish
    user reading Dutch badge texts was our fixed ``nl-NL``.
    """
    parts = (language or "").replace("_", "-").split("-")
    lang = parts[0].lower()
    if len(lang) != 2 or not lang.isalpha():
        return APP_LOCALE
    region = next((p for p in parts[1:] if len(p) == 2 and p.isalpha()), None)
    region = region or country
    if not region or len(region) != 2 or not region.isalpha():
        return lang
    return f"{lang}-{region.upper()}"


class BudbeeAccountClient:
    """Client for the Budbee app's login and inbox routes."""

    def __init__(
        self,
        session: aiohttp.ClientSession,
        jwt: str | None = None,
        locale: str = APP_LOCALE,
    ) -> None:
        """Initialise the client with an aiohttp session and an optional token."""
        self._session = session
        self._jwt = jwt
        self._locale = locale

    def _headers(self) -> dict[str, str]:
        headers = dict(APP_HEADERS)
        headers["App-Locale"] = self._locale
        if self._jwt:
            headers["Authorization"] = f"Bearer {self._jwt}"
        return headers

    async def async_start_login(self, phone: str) -> None:
        """Ask Budbee to text a login code to ``phone`` (E.164)."""
        async with self._session.post(
            START_LOGIN_URL, json={"phoneNumber": phone}, headers=self._headers()
        ) as response:
            # The body always carries a well-formed number, so a 400 can only
            # be Budbee refusing that number.
            if response.status == 400:
                raise BudbeeInvalidPhoneError
            if response.status != 200:
                raise BudbeeApiError(f"HTTP {response.status}")
            body = await _json(response)
        if isinstance(body, dict) and body.get("status") == "FAILED":
            raise BudbeeApiError(str(body.get("errorCode") or "FAILED"))

    async def async_complete_login(self, phone: str, code: str) -> dict[str, Any]:
        """Exchange the SMS code for the account token.

        Returns ``{"jwt", "consumerId"}`` only; the rest of the login response
        is the user's profile, which is never kept.
        """
        async with self._session.post(
            COMPLETE_LOGIN_URL,
            json={"phoneNumber": phone, "verificationMethod": "SMS", "otpCode": code},
            headers=self._headers(),
        ) as response:
            status = response.status
            body = await _json_or_none(response)
        jwt = body.get("jwt") if isinstance(body, dict) else None
        consumer_id = body.get("consumerId") if isinstance(body, dict) else None
        if status != 200 or not isinstance(jwt, str) or not jwt:
            # A rejected code has never been seen, so its shape is worth one
            # report. Status and error code only: the body echoes the number.
            _warn_once(
                "login:rejected",
                "Budbee did not accept a login code. If the code was correct, "
                "the login answer has changed."
                "\n  http=%s errorCode=%s",
                status,
                body.get("errorCode") if isinstance(body, dict) else None,
            )
            raise BudbeeInvalidCodeError
        consumer_id = consumer_id or _token_subject(jwt)
        if not consumer_id:
            raise BudbeeApiError("login answer without an account id")
        self._jwt = jwt
        return {"jwt": jwt, "consumerId": str(consumer_id)}

    async def async_check(self) -> None:
        """Raise :class:`BudbeeAuthError` when Budbee rejects the token."""
        # Only this route speaks for the token: on the inbox routes a 401 can
        # also mean the app headers were refused.
        try:
            body = await self._async_get(ME_URL)
        except BudbeeHttpError as err:
            if err.status in (401, 403):
                raise BudbeeAuthError from err
            raise
        if body.get("status") == "FAILED":
            raise BudbeeAuthError

    async def async_orders(self) -> tuple[list[Any], list[Any]]:
        """Return the inbox as ``(active, inactive)`` order lists."""
        return (
            await self._async_get_list(ACTIVE_ORDERS_URL),
            await self._async_get_list(INACTIVE_ORDERS_URL),
        )

    async def _async_get_list(self, url: str) -> list[Any]:
        body = await self._async_get(url)
        if (
            body.get("status") == "FAILED"
            and body.get("errorCode") == "BAD_REQUEST"
            and self._locale != APP_LOCALE
        ):
            # The inbox answers a header it does not accept with BAD_REQUEST.
            # Which locales Budbee accepts is unknown, so fall back to the one
            # that is known to work rather than failing every poll.
            _warn_once(
                "locale:refused",
                "Budbee refused the order inbox with app locale %s; "
                "using %s from now on.",
                self._locale,
                APP_LOCALE,
            )
            self._locale = APP_LOCALE
            body = await self._async_get(url)
        if body.get("status") == "FAILED":
            raise BudbeeApiError(str(body.get("errorCode") or "FAILED"))
        payload = body.get("payload")
        if not isinstance(payload, list):
            # An empty inbox is a list; anything else would read as "no
            # parcels" if accepted, so the poll fails instead.
            _warn_once(
                "inbox:not-a-list",
                "Budbee answered the order inbox in a shape we did not expect."
                "\n  payload type=%s",
                type(payload).__name__,
            )
            raise BudbeeApiError("unexpected inbox payload")
        return payload

    async def _async_get(self, url: str) -> dict[str, Any]:
        async with self._session.get(url, headers=self._headers()) as response:
            if response.status != 200:
                raise BudbeeHttpError(response.status)
            body = await _json(response)
        if not isinstance(body, dict):
            raise BudbeeApiError("unexpected body (not a JSON object)")
        return body


class BudbeeHttpError(BudbeeApiError):
    """A non-200 answer from an account route."""

    def __init__(self, status: int) -> None:
        """Keep the HTTP status for callers that branch on it."""
        super().__init__(f"HTTP {status}")
        self.status = status


def _token_subject(jwt: str) -> str | None:
    """Return the token's ``sub`` claim, which is the account id."""
    try:
        segment = jwt.split(".")[1]
        claims = json.loads(
            base64.urlsafe_b64decode(segment + "=" * (-len(segment) % 4))
        )
    except (IndexError, ValueError):
        return None
    subject = claims.get("sub") if isinstance(claims, dict) else None
    return str(subject) if subject else None


async def _json(response: aiohttp.ClientResponse) -> Any:
    try:
        return await response.json(content_type=None)
    except ValueError as err:
        raise BudbeeApiError(f"unparseable body ({err})") from err


async def _json_or_none(response: aiohttp.ClientResponse) -> Any:
    try:
        return await response.json(content_type=None)
    except ValueError:
        return None
