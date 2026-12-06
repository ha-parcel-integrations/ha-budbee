"""Tests for reading Budbee inbox items."""

import logging

import pytest

from custom_components.budbee.account.parcels import (
    is_cancelled,
    order_token,
    report_direction,
    report_inactive_not_delivered,
    report_item_shape,
)


@pytest.mark.parametrize(
    ("item", "token"),
    [
        ({"token": "A", "orderToken": "B"}, "A"),
        ({"token": "", "orderToken": " B "}, "B"),
        ({"token": 12345}, "12345"),
        ({"token": None, "orderToken": "C"}, "C"),
    ],
)
def test_order_token_tries_the_candidate_keys_in_order(item, token):
    assert order_token(item) == token


@pytest.mark.parametrize(
    "item", [{"id": 1, "address": "x"}, {"token": True}, {"trackingId": "C"}, "A"]
)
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
        ({"direction": "OUT"}, False, "direction"),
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


@pytest.mark.parametrize(
    "item", [{"type": "DELIVERY"}, {"type": "BOX"}, {"type": "RETURN"}, "A"]
)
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


@pytest.mark.parametrize(
    ("item", "cancelled"),
    [
        ({"consignment": {"cancelled": True}}, True),
        ({"consignment": {"cancelled": False}}, False),
        ({"consignment": None}, False),
        ({"type": "BOX"}, False),
        ("A", False),
    ],
)
def test_is_cancelled_reads_the_consignment_flag(item, cancelled):
    assert is_cancelled(item) is cancelled
