"""Tests for the Budbee account client."""

import base64
import json
import logging
from unittest.mock import AsyncMock, MagicMock

import pytest

from custom_components.budbee.account.client import (
    BudbeeAccountClient,
    BudbeeAuthError,
    BudbeeInvalidCodeError,
    BudbeeInvalidPhoneError,
    app_locale,
)
from custom_components.budbee.const import (
    ACTIVE_ORDERS_URL,
    COMPLETE_LOGIN_URL,
    INACTIVE_ORDERS_URL,
    ME_URL,
    START_LOGIN_URL,
)
from custom_components.budbee.tracking.api import BudbeeApiError

PHONE = "+31600001234"


def _response(status: int, body: object) -> AsyncMock:
    response = AsyncMock()
    response.status = status
    if isinstance(body, str):
        response.json = AsyncMock(side_effect=json.JSONDecodeError("x", body, 0))
    else:
        response.json = AsyncMock(return_value=body)
    return response


def _session(*replies: tuple[int, object]) -> MagicMock:
    """A session answering GETs and POSTs with the given replies, in order."""
    responses = [_response(status, body) for status, body in replies]

    def _call(url: str, **kwargs):
        response = responses.pop(0) if len(responses) > 1 else responses[0]
        ctx = MagicMock()
        ctx.__aenter__ = AsyncMock(return_value=response)
        ctx.__aexit__ = AsyncMock(return_value=False)
        return ctx

    session = MagicMock()
    session.get = MagicMock(side_effect=_call)
    session.post = MagicMock(side_effect=_call)
    return session


def _jwt(claims: dict) -> str:
    body = base64.urlsafe_b64encode(json.dumps(claims).encode()).decode().rstrip("=")
    return f"e30.{body}.sig"


def _ok(payload: object) -> dict:
    return {"status": "COMPLETED", "payload": payload, "errorCode": None}


async def test_every_request_sends_the_app_headers_and_the_token():
    session = _session((200, _ok({})), (200, _ok([])))
    client = BudbeeAccountClient(session, "test-token")

    await client.async_check()
    await client.async_orders()

    urls = [call.args[0] for call in session.get.call_args_list]
    assert urls == [ME_URL, ACTIVE_ORDERS_URL, INACTIVE_ORDERS_URL]
    for call in session.get.call_args_list:
        headers = call.kwargs["headers"]
        assert headers["Budbee-client"] == "native"
        assert headers["App-Version"] == headers["App-Native-Version"]
        assert headers["App-Native-Buildnumber"]
        assert headers["App-OS"] == "android"
        assert headers["App-Locale"]
        assert headers["Authorization"] == "Bearer test-token"


async def test_start_login_posts_the_number_without_a_token():
    session = _session((200, {"method": "SMS", "id": "x"}))
    await BudbeeAccountClient(session).async_start_login(PHONE)

    call = session.post.call_args
    assert call.args[0] == START_LOGIN_URL
    assert call.kwargs["json"] == {"phoneNumber": PHONE}
    assert "Authorization" not in call.kwargs["headers"]


@pytest.mark.parametrize(
    ("status", "body", "error"),
    [
        (400, {"errorCode": "UNKNOWN_ERROR"}, BudbeeInvalidPhoneError),
        (500, {}, BudbeeApiError),
        (200, {"status": "FAILED", "errorCode": "X"}, BudbeeApiError),
        (200, "not json", BudbeeApiError),
    ],
)
async def test_start_login_errors(status, body, error):
    with pytest.raises(error):
        await BudbeeAccountClient(_session((status, body))).async_start_login(PHONE)


async def test_complete_login_returns_only_the_token_and_the_account_id():
    session = _session(
        (200, {"jwt": "test-token", "consumerId": 42, "name": "x", "email": "y"})
    )
    client = BudbeeAccountClient(session)

    assert await client.async_complete_login(PHONE, "0123") == {
        "jwt": "test-token",
        "consumerId": "42",
    }
    assert session.post.call_args.args[0] == COMPLETE_LOGIN_URL
    assert session.post.call_args.kwargs["json"] == {
        "phoneNumber": PHONE,
        "verificationMethod": "SMS",
        "otpCode": "0123",
    }


async def test_complete_login_reads_the_account_id_from_the_token():
    token = _jwt({"iss": "Budbee", "sub": "consumer-1"})
    client = BudbeeAccountClient(_session((200, {"jwt": token})))

    assert (await client.async_complete_login(PHONE, "0123"))["consumerId"] == (
        "consumer-1"
    )


@pytest.mark.parametrize("token", ["opaque", _jwt({"iss": "Budbee"}), _jwt([1])])
async def test_complete_login_without_an_account_id_fails(token):
    client = BudbeeAccountClient(_session((200, {"jwt": token})))
    with pytest.raises(BudbeeApiError):
        await client.async_complete_login(PHONE, "0123")


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (400, {"errorCode": "INVALID_OTP", "phoneNumber": PHONE}),
        (200, {"consumerId": "consumer-1"}),
        (401, "not json"),
        (200, ["unexpected"]),
    ],
)
async def test_rejected_code_warns_once_without_the_body(caplog, status, body):
    caplog.set_level(logging.WARNING)
    client = BudbeeAccountClient(_session((status, body)))

    for _ in range(2):
        with pytest.raises(BudbeeInvalidCodeError):
            await client.async_complete_login(PHONE, "9999")

    warnings = [r for r in caplog.records if "did not accept a login" in r.message]
    assert len(warnings) == 1
    assert PHONE not in caplog.text
    assert f"http={status}" in warnings[0].message


async def test_failed_profile_is_an_auth_error():
    client = BudbeeAccountClient(
        _session((200, {"status": "FAILED", "payload": None, "errorCode": None}))
    )
    with pytest.raises(BudbeeAuthError):
        await client.async_check()


async def test_orders_returns_both_lists():
    session = _session((200, _ok([{"token": "A"}])), (200, _ok([])))
    assert await BudbeeAccountClient(session, "t").async_orders() == (
        [{"token": "A"}],
        [],
    )


@pytest.mark.parametrize(
    ("status", "body"),
    [
        (500, {}),
        (200, {"status": "FAILED", "errorCode": "BAD_REQUEST"}),
        (200, ["not", "an", "envelope"]),
        (200, "not json"),
    ],
)
async def test_orders_errors(status, body):
    with pytest.raises(BudbeeApiError):
        await BudbeeAccountClient(_session((status, body)), "t").async_orders()


async def test_orders_in_an_unknown_shape_fail_rather_than_read_as_empty(caplog):
    caplog.set_level(logging.WARNING)
    client = BudbeeAccountClient(_session((200, _ok({"orders": []}))), "t")
    with pytest.raises(BudbeeApiError):
        await client.async_orders()
    assert "payload type=dict" in caplog.text


@pytest.mark.parametrize("status", [401, 403])
async def test_a_rejected_token_on_the_profile_route_is_an_auth_failure(status):
    client = BudbeeAccountClient(_session((status, {})), "test-token")

    with pytest.raises(BudbeeAuthError):
        await client.async_check()


async def test_a_401_on_the_inbox_is_not_read_as_a_dead_login():
    client = BudbeeAccountClient(_session((401, {})), "test-token")

    with pytest.raises(BudbeeApiError) as err:
        await client.async_orders()
    assert not isinstance(err.value, BudbeeAuthError)


@pytest.mark.parametrize(
    ("language", "country", "expected"),
    [
        ("sv", "SE", "sv-SE"),
        ("nl", "NL", "nl-NL"),
        ("en", "SE", "en-SE"),
        ("en-GB", "SE", "en-GB"),
        ("pt-BR", None, "pt-BR"),
        ("zh-Hans", "CN", "zh-CN"),
        ("nb", None, "nb"),
        (None, "SE", "nl-NL"),
        ("", None, "nl-NL"),
    ],
)
def test_app_locale_follows_home_assistant(language, country, expected):
    assert app_locale(language, country) == expected


async def test_requests_send_the_given_locale():
    session = _session((200, _ok([])))
    await BudbeeAccountClient(session, "t", "sv-SE").async_orders()
    assert session.get.call_args.kwargs["headers"]["App-Locale"] == "sv-SE"


async def test_a_refused_locale_falls_back_to_the_default(caplog):
    caplog.set_level(logging.WARNING)
    refused = {"status": "FAILED", "errorCode": "BAD_REQUEST"}
    session = _session((200, refused), (200, _ok([{"token": "A"}])), (200, _ok([])))
    client = BudbeeAccountClient(session, "t", "xx-YY")
    assert await client.async_orders() == ([{"token": "A"}], [])
    locales = [c.kwargs["headers"]["App-Locale"] for c in session.get.call_args_list]
    assert locales == ["xx-YY", "nl-NL", "nl-NL"]
    assert "xx-YY" in caplog.text
