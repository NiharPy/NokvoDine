"""The loop that turns a `pending` row into a courier on a bike.

THE TWO PROPERTIES THIS FILE EXISTS FOR, and both are about what happens when
things go wrong rather than when they go right:

  * **Every courier refusing leaves the order alive and cooking.** The naive
    move — cancelling — destroys real food and makes `notify.py` tell the diner
    "You haven't been charged" about a meal that exists.
  * **A missed webhook does not strand an order.** The reconciler is the reason
    the webhook is allowed to be best-effort.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from app.delivery import registry
from app.delivery.base import CourierError
from app.delivery.dispatcher import MAX_ATTEMPTS, STALE_AFTER, DeliveryDispatcher
from app.delivery.fake import FakeCourier
from app.models.delivery import CourierProvider, CourierStat, DeliveryStatus
from app.models.order import Order, OrderStatus
from sqlalchemy import select


def _only(monkeypatch, courier):
    monkeypatch.setattr(registry, "build_courier", lambda account: courier)


# ------------------------------------------------------------------ booking


async def test_a_pending_delivery_is_booked(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    await account(restaurant)
    placed = await order(restaurant)
    row = await delivery(placed)
    courier = FakeCourier()
    _only(monkeypatch, courier)

    result = await DeliveryDispatcher(sessions).drain_once()

    await db.refresh(row)
    assert result["booked"] == 1
    assert row.status is DeliveryStatus.booked
    assert row.provider is CourierProvider.fake
    assert row.external_id == f"fake-delivery-{placed.code}"
    assert row.tracking_url
    # BOTH FEES, AND THE GAP BETWEEN THEM IS THE POINT: what the diner was
    # billed (`orders.delivery_paise` — here the flat fee, because this order
    # was placed before couriers existed for it) against what the courier
    # actually charged when the kitchen accepted minutes later. Writing the
    # booking-time quote into both would make the variance zero by
    # construction, which is the one thing these columns exist to measure.
    assert row.quoted_fee_paise == placed.delivery_paise
    assert row.booked_fee_paise > 0
    assert row.booked_fee_paise != row.quoted_fee_paise
    # "Why this courier?", answerable a week later without re-quoting.
    assert row.decision["chosen"] == "fake"


async def test_the_quote_is_for_when_the_food_is_ready(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    """Not for now. Booking at acceptance only makes sense if the driver is
    asked to arrive as the food does — otherwise a rider waits out
    twenty-five minutes of cooking."""
    await account(restaurant)
    placed = await order(restaurant)
    await delivery(placed)
    courier = FakeCourier()
    _only(monkeypatch, courier)

    before = datetime.now(UTC)
    await DeliveryDispatcher(sessions).drain_once()

    assert courier.quotes  # it was actually asked
    # `prep_time_minutes` is 25 on the fixture kitchen, so the driver is asked
    # for in about twenty-five minutes — not now.
    asked_for = courier.ready_at[0]
    assert asked_for - before >= timedelta(minutes=24)
    assert asked_for - before <= timedelta(minutes=26)


async def test_booking_counts_toward_reliability(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    """Counters, not a scan. `booked` is the denominator every ranking uses."""
    await account(restaurant)
    await delivery(await order(restaurant))
    _only(monkeypatch, FakeCourier())

    await DeliveryDispatcher(sessions).drain_once()

    stat = (
        await db.execute(
            select(CourierStat).where(CourierStat.restaurant_id == restaurant.id)
        )
    ).scalar_one()
    assert stat.booked == 1
    assert stat.delivered == 0
    assert stat.pickup_eta_samples == 1


async def test_a_booked_delivery_is_not_booked_again(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    """The candidate query is `pending` only. A second tick that re-booked
    would put two couriers on one order, which the partial unique index also
    refuses."""
    await account(restaurant)
    await delivery(await order(restaurant))
    courier = FakeCourier()
    _only(monkeypatch, courier)

    dispatcher = DeliveryDispatcher(sessions)
    await dispatcher.drain_once()
    await dispatcher.drain_once()

    assert len(courier.bookings) == 1


# ----------------------------------------------------------------- failing


async def test_no_courier_leaves_the_order_alive_and_cooking(
    db, sessions, restaurant, order, delivery
):
    """⚠️ THE ONE THAT MATTERS.

    `app/orders/sla.py:39-41`: orders mid-cook are "FLAGGED AND NEVER TOUCHED
    … only a human can decide what happened to real food". No courier account
    exists here, so nothing can be booked — and the order must not move.
    """
    placed = await order(restaurant)
    row = await delivery(placed)

    result = await DeliveryDispatcher(sessions).drain_once()

    await db.refresh(row)
    await db.refresh(placed)
    assert result["failed"] == 1
    assert row.status is DeliveryStatus.failed
    assert "no courier" in row.last_error
    # The food exists and is being cooked. Nothing about the order changed.
    assert placed.status is OrderStatus.preparing
    assert placed.cancelled_by is None


async def test_a_refusal_to_book_is_retried_before_it_is_given_up_on(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    """Not terminal while attempts remain. The circuit breaker is what stops a
    genuinely dead courier being retried forever."""

    class _Broken(FakeCourier):
        async def book(self, quote, *, reference, items=None):
            raise CourierError("uber is having an afternoon")

    await account(restaurant)
    row = await delivery(await order(restaurant))
    _only(monkeypatch, _Broken())

    dispatcher = DeliveryDispatcher(sessions)
    await dispatcher.drain_once()
    await db.refresh(row)

    assert row.status is DeliveryStatus.pending  # still a candidate
    assert row.attempts == 1
    assert "afternoon" in row.last_error


async def test_it_gives_up_after_the_attempt_cap(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    """Bounded, so a broken courier does not loop forever and bury the
    evidence — the `MAX_ATTEMPTS` idiom from `notifier.py`."""

    class _Broken(FakeCourier):
        async def book(self, quote, *, reference, items=None):
            raise CourierError("nope")

    acct = await account(restaurant)
    row = await delivery(await order(restaurant))
    _only(monkeypatch, _Broken())
    dispatcher = DeliveryDispatcher(sessions)

    for _ in range(MAX_ATTEMPTS):
        # The circuit breaker would otherwise retire this courier at three
        # failures, before the attempt cap is reached. This test is about the
        # cap; the breaker has its own, in `test_dispatch.py`.
        acct.consecutive_failures = 0
        acct.circuit_open_until = None
        await db.commit()
        await dispatcher.drain_once()

    await db.refresh(row)
    assert row.attempts == MAX_ATTEMPTS
    assert row.status is DeliveryStatus.failed
    assert "nope" in row.last_error


async def test_an_order_without_an_address_is_never_a_candidate(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    """Two of the three placement paths never ask for one. A dropoff nobody
    collected cannot be quoted, let alone driven to."""
    await account(restaurant)
    placed = await order(
        restaurant, delivery_address_text=None, delivery_lat=None, delivery_lng=None
    )
    row = await delivery(placed)
    courier = FakeCourier()
    _only(monkeypatch, courier)

    await DeliveryDispatcher(sessions).drain_once()

    await db.refresh(row)
    # It got as far as the fan-out, where `covers()` correctly called it
    # unquotable rather than "we do not serve you".
    assert row.status is DeliveryStatus.failed
    assert courier.quotes == []


# -------------------------------------------------------------- reconciling


async def test_a_stale_delivery_is_re_checked(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    """⚠️ A MISSED WEBHOOK MUST NOT STRAND AN ORDER.

    This is what makes the callback allowed to be best-effort.
    """
    await account(restaurant)
    row = await delivery(
        await order(restaurant),
        status=DeliveryStatus.booked,
        provider=CourierProvider.fake,
        external_id="fake-delivery-1",
    )
    row.updated_at = datetime.now(UTC) - STALE_AFTER - timedelta(minutes=1)
    await db.commit()

    courier = FakeCourier(track_status="delivered")
    _only(monkeypatch, courier)

    result = await DeliveryDispatcher(sessions).drain_once()

    await db.refresh(row)
    assert result["checked"] == 1
    assert courier.tracked == ["fake-delivery-1"]
    assert row.status is DeliveryStatus.delivered
    assert row.delivered_at is not None


async def test_a_fresh_delivery_is_left_alone(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    """Polling every live delivery every ten seconds would spend a courier's
    rate limit on news the webhook was about to deliver anyway."""
    await account(restaurant)
    await delivery(
        await order(restaurant),
        status=DeliveryStatus.booked,
        provider=CourierProvider.fake,
        external_id="fake-delivery-1",
    )
    courier = FakeCourier(track_status="delivered")
    _only(monkeypatch, courier)

    result = await DeliveryDispatcher(sessions).drain_once()

    assert result["checked"] == 0
    assert courier.tracked == []


async def test_delivery_updates_the_reliability_counters(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    await account(restaurant)
    row = await delivery(
        await order(restaurant),
        status=DeliveryStatus.booked,
        provider=CourierProvider.fake,
        external_id="fake-delivery-1",
    )
    row.updated_at = datetime.now(UTC) - STALE_AFTER - timedelta(minutes=1)
    await db.commit()
    _only(monkeypatch, FakeCourier(track_status="delivered"))

    await DeliveryDispatcher(sessions).drain_once()

    stat = (
        await db.execute(
            select(CourierStat).where(CourierStat.restaurant_id == restaurant.id)
        )
    ).scalar_one()
    assert stat.delivered == 1


# ----------------------------------------------------------------- tenancy


async def test_another_restaurants_delivery_is_never_booked_on_this_account(
    db, sessions, restaurant, other_restaurant, account, order, delivery, monkeypatch
):
    """Tenancy is enforced once, in the registry. The dispatcher reads a
    delivery's OWN `restaurant_id`, so a courier account cannot be borrowed."""
    await account(other_restaurant)
    row = await delivery(await order(restaurant))
    courier = FakeCourier()
    _only(monkeypatch, courier)

    await DeliveryDispatcher(sessions).drain_once()

    await db.refresh(row)
    assert row.status is DeliveryStatus.failed
    assert courier.quotes == []
