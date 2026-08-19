"""Admission control: refusing well.

`is_open_at` is pure, so opening hours get tested exhaustively without a
database or a clock. That matters more than it sounds — the overnight case below
is the one every naive implementation gets wrong, and it is not rare: a kitchen
open 18:00–02:00 is an ordinary Indian restaurant.
"""

from __future__ import annotations

from datetime import UTC, datetime, time

import pytest

from app.orders.admission import Refusal, check, is_open_at


# --------------------------------------------------------------------- hours
@pytest.mark.parametrize(
    "hour,expected",
    [(10, False), (11, True), (15, True), (22, True), (23, False), (3, False)],
)
def test_ordinary_hours(hour, expected):
    assert is_open_at(time(hour), time(11), time(23)) is expected


@pytest.mark.parametrize(
    "hour,expected",
    [
        (15, False), (17, False),
        (18, True), (23, True),   # before midnight
        (0, True), (1, True),     # after midnight — the half everyone forgets
        (2, False), (3, False),
    ],
)
def test_overnight_hours_wrap_midnight(hour, expected):
    """Open 18:00–02:00.

    `opens <= now <= closes` says this kitchen is NEVER open: 23:00 is not
    between 18:00 and 02:00, and neither is 01:00. When the window wraps
    midnight the test has to invert to an OR.
    """
    assert is_open_at(time(hour), time(18), time(2)) is expected


def test_unconfigured_hours_mean_always_open():
    """Every restaurant row that exists today has NULLs here. This feature must
    not retroactively close any of them."""
    assert is_open_at(time(3), None, None) is True
    assert is_open_at(time(3), time(11), None) is True
    assert is_open_at(time(3), None, time(23)) is True


def test_equal_open_and_close_is_a_24_hour_kitchen():
    for hour in (0, 6, 13, 23):
        assert is_open_at(time(hour), time(0), time(0)) is True


# ----------------------------------------------------------------- the gate
def _check(**overrides):
    kwargs = {
        "restaurant_name": "Spice Route Kitchen",
        "opens_at": time(11),
        "closes_at": time(23),
        "timezone": "Asia/Kolkata",
        "accepts_orders": True,
        "max_concurrent_orders": 0,
        "live_order_count": 0,
        "unavailable_names": [],
        "now": datetime(2026, 8, 19, 15, 0, tzinfo=UTC),
    }
    kwargs.update(overrides)
    return check(**kwargs)


def test_an_ordinary_order_is_admitted():
    assert _check().allowed is True


def test_a_closed_kitchen_says_when_it_opens():
    """"Could not place order" is not an answer. "We open at 11am" is."""
    verdict = _check(now=datetime(2026, 8, 19, 3, 0, tzinfo=UTC))
    assert verdict.allowed is False
    assert verdict.refusal is Refusal.closed
    assert "11am" in verdict.message


def test_paused_is_distinct_from_closed():
    """Different sentences. Telling a diner to come back at 11am when the
    kitchen is open and simply full is a wrong answer, not a vague one."""
    verdict = _check(accepts_orders=False)
    assert verdict.refusal is Refusal.paused
    assert "11am" not in verdict.message


def test_capacity_is_enforced_only_when_set():
    assert _check(max_concurrent_orders=0, live_order_count=99).allowed is True
    assert _check(max_concurrent_orders=5, live_order_count=4).allowed is True
    at_limit = _check(max_concurrent_orders=5, live_order_count=5)
    assert at_limit.refusal is Refusal.at_capacity


def test_an_unavailable_dish_is_named():
    """The diner can act on this immediately, which is why it is checked first
    and why the dish is named rather than counted."""
    verdict = _check(unavailable_names=["Chicken 65"])
    assert verdict.refusal is Refusal.unavailable_items
    assert "Chicken 65" in verdict.message


def test_availability_outranks_every_other_refusal():
    """A diner told "we're closed" who then fixes their cart and retries at 11am
    only to be told the dish is gone has been failed twice."""
    verdict = _check(
        now=datetime(2026, 8, 19, 3, 0, tzinfo=UTC),
        accepts_orders=False,
        max_concurrent_orders=1,
        live_order_count=9,
        unavailable_names=["Gulab Jamun"],
    )
    assert verdict.refusal is Refusal.unavailable_items


def test_an_unknown_timezone_does_not_stop_a_restaurant_trading():
    """A misconfigured timezone is a config bug. It must not be able to close a
    kitchen — it falls back to UTC and carries on."""
    assert _check(timezone="Mars/Olympus_Mons", opens_at=None, closes_at=None).allowed
