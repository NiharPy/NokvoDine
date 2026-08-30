"""Asking every courier at once, and the three ways of not asking one.

WHAT THE WORD "OPTIMISED" ACTUALLY COMES DOWN TO, and each of these is a test:

    disabled / circuit open   no network call at all
    covers() says no          no network call at all
    quote() misses the budget scored unavailable, does not delay the order

The last is the one that matters most. A fan-out is only as fast as its slowest
member unless something stops waiting, and a diner is on the other end of this.

And the one that matters most for correctness: a courier account belonging to
another restaurant is never quoted and never booked.
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta

import pytest

from app.delivery import registry
from app.delivery.base import Address, Coverage, CourierError
from app.delivery.dispatch import QUOTE_DEADLINE_SECONDS, select_courier
from app.delivery.fake import FakeCourier
from app.delivery.registry import COOLING, FAILURES_BEFORE_OPEN
from app.models.delivery import CourierProvider

KITCHEN = Address(line="Test Kitchen", latitude=17.4126, longitude=78.4392)
NEARBY = Address(line="Flat 402, Banjara Hills", latitude=17.4239, longitude=78.4738)
# Genuinely outside the fake's 20 km limit. Shamshabad (17.24, 78.43) was
# the first choice and is 19.4 km out — inside it, which the test caught.
FAR = Address(line="Bhongir", latitude=17.5100, longitude=78.8800)
UNGEOCODED = Address(line="Behind the Ganesh temple, Kondapur")

READY = datetime.now(UTC) + timedelta(minutes=25)


async def _select(db, restaurant, dropoff=NEARBY, **kwargs):
    return await select_courier(
        db,
        restaurant.id,
        KITCHEN,
        dropoff,
        pickup_ready_at=READY,
        order_value_paise=50_000,
        **kwargs,
    )


def _only(monkeypatch, courier):
    """Make the registry build exactly this courier instance."""
    monkeypatch.setattr(registry, "build_courier", lambda account: courier)


# ------------------------------------------------------------------ the seam


async def test_a_courier_is_asked_and_its_quote_wins(
    db, restaurant, account, monkeypatch
):
    await account(restaurant)
    courier = FakeCourier()
    _only(monkeypatch, courier)

    selection = await _select(db, restaurant)

    assert selection.found
    assert selection.winner.provider == "fake"
    assert len(courier.quotes) == 1
    # The quote is for when the food is READY, not for now. Booking a driver
    # for a dish with twenty-five minutes of cooking left buys nothing.
    assert selection.winner.quote.fee_paise > 0


async def test_no_account_means_no_courier_and_no_error(db, restaurant):
    """Not an error. The caller falls back to the flat delivery fee."""
    selection = await _select(db, restaurant)

    assert not selection.found
    assert selection.decision["chosen"] is None


async def test_a_disabled_account_is_never_asked(
    db, restaurant, account, monkeypatch
):
    """An account that exists is not one the restaurant agreed to use."""
    row = await account(restaurant)
    row.enabled = False
    await db.commit()
    courier = FakeCourier()
    _only(monkeypatch, courier)

    selection = await _select(db, restaurant)

    assert not selection.found
    assert courier.quotes == []


# ------------------------------------------------------------- not asking


async def test_an_address_out_of_range_costs_no_network_call(
    db, restaurant, account, monkeypatch
):
    """`covers()` is local. A courier that does not go there is free to skip."""
    await account(restaurant)
    courier = FakeCourier()
    _only(monkeypatch, courier)

    selection = await _select(db, restaurant, dropoff=FAR)

    assert not selection.found
    assert courier.quotes == []
    assert selection.decision["skipped_coverage"][0]["coverage"] == Coverage.no.value


async def test_an_ungeocoded_address_is_unquotable_not_uncovered(
    db, restaurant, account, monkeypatch
):
    """THE THREE-STATE COVERAGE ANSWER, AND WHY IT IS THREE.

    An address nobody geocoded cannot be quoted by anyone — but "no" would read
    as "we do not serve you", and the distinction is the difference between a
    fixable data problem and a refusal.
    """
    await account(restaurant)
    courier = FakeCourier()
    _only(monkeypatch, courier)

    selection = await _select(db, restaurant, dropoff=UNGEOCODED)

    assert not selection.found
    assert courier.quotes == []
    assert (
        selection.decision["skipped_coverage"][0]["coverage"]
        == Coverage.unquotable.value
    )


async def test_a_refusal_is_not_a_failure(db, restaurant, account, monkeypatch):
    """`quote()` returning None means "nobody free" — a normal Tuesday.

    It must not count against the courier, or the honest fast "no" you want
    couriers to give becomes the answer that gets them retired.
    """
    row = await account(restaurant)
    _only(monkeypatch, FakeCourier(refuse=True))

    selection = await _select(db, restaurant)
    await db.commit()
    await db.refresh(row)

    assert not selection.found
    assert row.consecutive_failures == 0


# --------------------------------------------------------------- the deadline


class _Slow(FakeCourier):
    """A courier that never answers. There is always one."""

    async def quote(self, *args, **kwargs):
        await asyncio.sleep(60)


async def test_a_slow_courier_is_dropped_rather_than_waited_for(
    db, restaurant, account, monkeypatch
):
    """THE OPTIMISATION, ASSERTED IN WALL-CLOCK TIME.

    Total latency is the budget, not the sum and not the worst case.
    """
    await account(restaurant)
    _only(monkeypatch, _Slow())

    started = asyncio.get_running_loop().time()
    selection = await _select(db, restaurant)
    elapsed = asyncio.get_running_loop().time() - started

    assert not selection.found
    assert elapsed < QUOTE_DEADLINE_SECONDS + 1.0


async def test_one_slow_courier_does_not_hold_up_a_fast_one(
    db, restaurant, account, monkeypatch
):
    """The whole reason the fan-out is parallel."""
    await account(restaurant, provider=CourierProvider.fake)
    await account(restaurant, provider=CourierProvider.uber_direct)

    built = iter([_Slow(), FakeCourier(fee_paise=4200)])
    monkeypatch.setattr(registry, "build_courier", lambda account: next(built))

    started = asyncio.get_running_loop().time()
    selection = await _select(db, restaurant)
    elapsed = asyncio.get_running_loop().time() - started

    assert selection.found
    assert selection.winner.quote.fee_paise == 4200
    assert elapsed < QUOTE_DEADLINE_SECONDS + 1.0


# ---------------------------------------------------------- circuit breaker


async def test_repeated_failures_open_the_circuit(
    db, restaurant, account, monkeypatch
):
    class _Broken(FakeCourier):
        async def quote(self, *args, **kwargs):
            raise CourierError("upstream is down")

    row = await account(restaurant)
    _only(monkeypatch, _Broken())

    for _ in range(FAILURES_BEFORE_OPEN):
        await _select(db, restaurant)
    await db.commit()
    await db.refresh(row)

    assert row.consecutive_failures >= FAILURES_BEFORE_OPEN
    assert row.circuit_open(now=datetime.now(UTC))


async def test_an_open_circuit_costs_no_network_call(
    db, restaurant, account, monkeypatch
):
    """The point of the breaker: stop rediscovering a known outage."""
    row = await account(restaurant)
    row.circuit_open_until = datetime.now(UTC) + COOLING
    await db.commit()
    courier = FakeCourier()
    _only(monkeypatch, courier)

    selection = await _select(db, restaurant)

    assert not selection.found
    assert courier.quotes == []


async def test_the_breaker_lives_in_the_database_not_in_memory(
    db, restaurant, account, monkeypatch
):
    """SEVERAL REPLICAS, ONE TRUTH.

    An in-process breaker is one each worker has to learn separately, so a
    courier that is down gets rediscovered once per process per window. A fresh
    "process" reading the same row must already know.
    """
    row = await account(restaurant)
    registry.record_failure(row)
    registry.record_failure(row)
    registry.record_failure(row)
    await db.commit()

    reread = await registry.couriers_for(db, restaurant.id)

    assert reread == []


async def test_a_working_call_forgets_the_streak(db, restaurant, account):
    """Consecutive, not cumulative. A courier that fails twice a week and works
    the rest of the time is fine, and a counter that only went up would retire
    it eventually for no reason."""
    row = await account(restaurant, consecutive_failures=2)

    registry.record_success(row)

    assert row.consecutive_failures == 0
    assert row.circuit_open_until is None


# ----------------------------------------------------------------- tenancy


async def test_another_restaurants_courier_is_never_asked(
    db, restaurant, other_restaurant, account, monkeypatch
):
    """THE TEST THAT MATTERS MOST.

    Tenancy is enforced once, in the registry, so nothing downstream — the
    fan-out, the router, the dispatcher — can reach another restaurant's
    account or the credentials on it.
    """
    await account(other_restaurant)
    courier = FakeCourier()
    _only(monkeypatch, courier)

    selection = await _select(db, restaurant)

    assert not selection.found
    assert courier.quotes == []
    assert await registry.couriers_for(db, restaurant.id) == []
    assert len(await registry.couriers_for(db, other_restaurant.id)) == 1


async def test_the_decision_is_recorded_with_its_alternatives(
    db, restaurant, account, monkeypatch
):
    """So a retry does not re-quote, and a human can answer "why this one?"."""
    await account(restaurant, provider=CourierProvider.fake)
    await account(restaurant, provider=CourierProvider.uber_direct)
    built = iter([FakeCourier(fee_paise=9000), FakeCourier(fee_paise=4000)])
    monkeypatch.setattr(registry, "build_courier", lambda account: next(built))

    selection = await _select(db, restaurant)

    assert selection.found
    assert len(selection.decision["considered"]) == 2
    assert selection.decision["chosen"] == selection.winner.provider
