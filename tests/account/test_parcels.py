"""Tests for reading Budbee inbox items."""

import logging

import pytest

from custom_components.budbee.account.parcels import (
    order_token,
    report_direction,
    report_inactive_not_delivered,
    report_item_shape,
)


@pytest.mark.parametrize(
    ("item", "token"),
    [
        ({"orderToken": "A", "token": "B"}, "A"),
        ({"orderToken": "", "token": " B "}, "B"),
        ({"trackingId": 12345}, "12345"),
        ({"orderToken": None, "token": None, "trackingId": "C"}, "C"),
    ],
)
def test_order_token_tries_the_candidate_keys_in_order(item, token):
    assert order_token(item) == token


@pytest.mark.parametrize("item", [{"id": 1, "address": "x"}, {"token": True}, "A"])
def test_an_item_without_a_token_warns_with_its_keys_only(caplog, item):
    caplog.set_level(logging.WARNING)
    assert order_token(item) is None
    assert order_token(item) is None
    warnings = [r for r in caplog.records if "no order token" in r.message]
    assert len(warnings) == 1
    if isinstance(item, dict) and "address" in item:
        assert "address,id" in warnings[0].message
        assert "'x'" not in caplog.text


def test_first_item_reports_keys_and_types_once(caplog):
    caplog.set_level(logging.WARNING)
    report_item_shape({"orderToken": "SECRET", "eta": None, "count": 2})
    report_item_shape({"other": "shape"})
    report_item_shape("not a dict")
    warnings = [r for r in caplog.records if "first parcel seen" in r.message]
    assert len(warnings) == 1
    assert "count: int, eta: NoneType, orderToken: str" in warnings[0].message
    assert "SECRET" not in caplog.text


@pytest.mark.parametrize(
    ("item", "outgoing", "signal"),
    [
        ({"sender": "x"}, False, "sender"),
        ({"type": "RETURN"}, False, "type=RETURN"),
        ({"type": "Sent"}, False, "type=Sent"),
        ({"type": "DELIVERY"}, True, "tracking route reads it as outgoing"),
    ],
)
def test_direction_signals_warn_once(caplog, item, outgoing, signal):
    caplog.set_level(logging.WARNING)
    report_direction(item, outgoing)
    report_direction(item, outgoing)
    warnings = [r for r in caplog.records if "may be one you are" in r.message]
    assert len(warnings) == 1
    assert signal in warnings[0].message


@pytest.mark.parametrize("item", [{"type": "DELIVERY"}, {"type": 3}, "A"])
def test_no_direction_signal_stays_quiet(caplog, item):
    caplog.set_level(logging.WARNING)
    report_direction(item, False)
    assert not caplog.records


def test_inactive_not_delivered_warns_once_per_status(caplog):
    caplog.set_level(logging.WARNING)
    for status in ("Miss", "Miss", None):
        report_inactive_not_delivered(status)
    warnings = [r for r in caplog.records if "finished Budbee order" in r.message]
    assert len(warnings) == 2
