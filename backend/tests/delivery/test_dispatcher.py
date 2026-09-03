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
from app.delivery.base import CourierError, CourierFundsExhausted
from app.delivery.dispatcher import MAX_ATTEMPTS, STALE_AFTER, DeliveryDispatcher
from app.delivery.fake import FakeCourier
from app.models.delivery import FUNDS_COOLING, CourierProvider, CourierStat, DeliveryStatus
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


# ------------------------------------------------------------ the delivery wallet
#
# Courier delivery is prepaid. The dispatcher is the last place that can decline
# to spend money and the only place that knows what was actually spent, so both
# halves of the rule live here.
#
# ⚠️ A RESTAURANT WITH NO WALLET IS NOT ON THE PREPAID MODEL and books exactly
# as it did before any of this existed. Every test below that asserts a refusal
# has a sibling asserting that absence is not a refusal — because collapsing the
# two would have stopped delivery for every restaurant on the platform.


async def _wallet(db, restaurant, balance_paise: int):
    from app.wallet import service as wallet_service

    purse = await wallet_service.open_wallet(db, restaurant.id)
    if balance_paise:
        await wallet_service.credit(
            db, purse, balance_paise, payment_id=f"pay_{restaurant.id}_{balance_paise}"
        )
    await db.commit()
    await db.refresh(purse)
    return purse


async def test_a_booking_is_debited_from_the_wallet_at_the_price_paid(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    """⚠️ THE BOOKED FEE, NOT THE QUOTED ONE. `booked_fee_paise` is the only
    place the courier's real charge is known, and the wallet is what pays it."""
    from app.models.wallet import WalletEntryKind
    from app.wallet import service as wallet_service

    purse = await _wallet(db, restaurant, 50_000)
    await account(restaurant)
    placed = await order(restaurant)
    row = await delivery(placed)
    _only(monkeypatch, FakeCourier())

    await DeliveryDispatcher(sessions).drain_once()

    await db.refresh(row)
    await db.refresh(purse)
    assert row.status is DeliveryStatus.booked
    assert purse.balance_paise == 50_000 - row.booked_fee_paise

    from app.models.wallet import WalletEntry

    entry = (
        await db.execute(
            select(WalletEntry).where(WalletEntry.delivery_id == row.id)
        )
    ).scalars().one()
    assert entry.kind is WalletEntryKind.debit
    assert entry.amount_paise == -row.booked_fee_paise
    assert entry.balance_after_paise == purse.balance_paise
    assert await wallet_service.ledger_total(db, purse.id) == purse.balance_paise


async def test_nothing_is_booked_when_the_wallet_cannot_cover_the_quote(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    """⚠️ ASKED BEFORE `book()`, because once that returns the food is committed
    and the only remaining question is how to record what it cost."""
    purse = await _wallet(db, restaurant, 100)
    await account(restaurant)
    placed = await order(restaurant)
    row = await delivery(placed)
    courier = FakeCourier()
    _only(monkeypatch, courier)

    result = await DeliveryDispatcher(sessions).drain_once()

    await db.refresh(row)
    await db.refresh(purse)
    assert result["booked"] == 0
    assert row.status is DeliveryStatus.pending
    assert row.external_id is None
    assert purse.balance_paise == 100, "nothing was spent"
    assert "wallet" in row.last_error.lower()


async def test_a_held_delivery_burns_no_attempt(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    """⚠️ NOT A COURIER FAILURE. No third party refused anything, and spending
    the attempt budget on a funding problem would abandon the order to a human
    for something a top-up fixes. The row stays pending and waits."""
    await _wallet(db, restaurant, 100)
    await account(restaurant)
    placed = await order(restaurant)
    row = await delivery(placed)
    _only(monkeypatch, FakeCourier())

    for _ in range(MAX_ATTEMPTS + 2):
        await DeliveryDispatcher(sessions).drain_once()

    await db.refresh(row)
    assert row.attempts == 0
    assert row.status is DeliveryStatus.pending


async def test_topping_up_releases_a_held_delivery(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    """The whole reason a held delivery is not abandoned."""
    from app.wallet import service as wallet_service

    purse = await _wallet(db, restaurant, 100)
    await account(restaurant)
    placed = await order(restaurant)
    row = await delivery(placed)
    _only(monkeypatch, FakeCourier())
    await DeliveryDispatcher(sessions).drain_once()
    await db.refresh(row)
    assert row.status is DeliveryStatus.pending

    await wallet_service.credit(db, purse, 50_000, payment_id="pay_rescue")
    await db.commit()
    result = await DeliveryDispatcher(sessions).drain_once()

    await db.refresh(row)
    assert result["booked"] == 1
    assert row.status is DeliveryStatus.booked


async def test_a_restaurant_with_no_wallet_books_exactly_as_before(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    """⚠️ THE ROLLOUT GUARD, at the point that would have broken the platform."""
    from app.wallet import service as wallet_service

    assert await wallet_service.wallet_for(db, restaurant.id) is None
    await account(restaurant)
    placed = await order(restaurant)
    row = await delivery(placed)
    _only(monkeypatch, FakeCourier())

    result = await DeliveryDispatcher(sessions).drain_once()

    await db.refresh(row)
    assert result["booked"] == 1
    assert row.status is DeliveryStatus.booked


async def test_a_booking_that_costs_more_than_quoted_overdraws_by_the_variance(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    """⚠️ THE ONE PERMITTED OVERDRAFT, and it is bounded by a single delivery.

    Affordability is asked against what the DINER was shown; the debit is what
    the courier actually charged, and §51 records that those differ. By then
    the courier is carrying the food — un-booking needs a cancel call that can
    itself fail, and dropping the debit would lose a charge that really
    happened. `covers()` then refuses the next one, which is the bound.
    """
    from app.wallet import service as wallet_service

    courier = FakeCourier()
    placed = await order(restaurant)
    # Exactly what the diner was shown, so the pre-book check passes and the
    # booked price is the only thing that can overdraw it.
    purse = await _wallet(db, restaurant, placed.delivery_paise)

    real_book = courier.book

    async def _dearer(quote, **kwargs):
        import dataclasses

        booking = await real_book(quote, **kwargs)
        # `Booking` is frozen, so a courier that charges more than it quoted is
        # modelled by replacing the value rather than mutating it.
        return dataclasses.replace(
            booking, fee_paise=placed.delivery_paise + 2_500
        )

    monkeypatch.setattr(courier, "book", _dearer)
    await account(restaurant)
    row = await delivery(placed)
    _only(monkeypatch, courier)

    await DeliveryDispatcher(sessions).drain_once()

    await db.refresh(row)
    await db.refresh(purse)
    assert row.status is DeliveryStatus.booked
    assert row.booked_fee_paise == placed.delivery_paise + 2_500
    assert purse.balance_paise == -2_500
    assert purse.covers(1) is False, "the overdraft must not be allowed to grow"
    assert await wallet_service.ledger_total(db, purse.id) == purse.balance_paise


# --------------------------------------------------- a courier's own wallet
#
# README §73. Not `delivery_wallets` (tested above) — a wallet on the
# COURIER'S OWN account, which NOKVO can only be refused by, never read.


class _Dry(FakeCourier):
    """A courier whose account has run out of money, until told otherwise."""

    def __init__(self) -> None:
        super().__init__()
        self.dry = True
        self.asked = 0

    async def book(self, quote, *, reference, items=None):
        self.asked += 1
        if self.dry:
            raise CourierFundsExhausted("wallet balance too low")
        return await super().book(quote, reference=reference, items=items)


async def test_a_funds_exhausted_courier_holds_and_burns_no_attempt(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    """⚠️ NOT A COURIER FAILURE, same reasoning as `test_a_held_delivery_burns_
    no_attempt` above: nothing about Pidge is unreliable, its account is just
    out of money, so `_book` gives the attempt back rather than spending it."""
    acct = await account(restaurant, provider=CourierProvider.pidge)
    row = await delivery(await order(restaurant))
    courier = _Dry()
    _only(monkeypatch, courier)

    await DeliveryDispatcher(sessions).drain_once()
    await db.refresh(row)
    await db.refresh(acct)

    assert row.status is DeliveryStatus.pending
    assert row.attempts == 0
    assert acct.funds_exhausted_at is not None
    assert "wallet" in row.last_error.lower()

    # A second tick, still inside FUNDS_COOLING: held before the courier is
    # ever asked again — the pre-check in `_book`, not a retried refusal.
    await DeliveryDispatcher(sessions).drain_once()
    await db.refresh(row)
    assert courier.asked == 1
    assert row.attempts == 0


async def test_the_hold_releases_on_its_own_once_funds_cooling_elapses(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    """The whole reason a held delivery is not abandoned — same as the wallet's
    own `test_topping_up_releases_a_held_delivery`, but nobody has to press
    anything: the next tick past `FUNDS_COOLING` simply tries again."""
    acct = await account(restaurant, provider=CourierProvider.pidge)
    row = await delivery(await order(restaurant))
    courier = _Dry()
    _only(monkeypatch, courier)

    await DeliveryDispatcher(sessions).drain_once()
    await db.refresh(row)
    assert row.status is DeliveryStatus.pending

    # The restaurant topped up on Pidge's own dashboard — nothing here can see
    # that directly, only that enough time has passed to ask again.
    await db.refresh(acct)
    acct.funds_exhausted_at = datetime.now(UTC) - FUNDS_COOLING - timedelta(seconds=1)
    courier.dry = False
    await db.commit()

    result = await DeliveryDispatcher(sessions).drain_once()
    await db.refresh(row)
    await db.refresh(acct)

    assert result["booked"] == 1
    assert row.status is DeliveryStatus.booked
    assert acct.funds_exhausted_at is None, "a successful booking proves the wallet is funded"
