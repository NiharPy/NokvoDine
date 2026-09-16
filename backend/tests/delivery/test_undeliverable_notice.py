"""Cooked, and nobody will carry it — the one delivery failure a diner is told.

⚠️ **THIS IS NOT A RE-ADDED PROGRESS PING.** `app/orders/notify.py` deleted the
`ready` and `out_for_delivery` messages when the tracker became a live flow,
because they "said nothing the diner could not already see — notification for
its own sake, three pings for one meal", and kept `cancelled` and `order_slow`
under one rule: *"the product reaching out to say something the diner cannot
otherwise learn"*.

A dispatch that gives up passes that rule and nothing else did. `_give_up`
deliberately leaves the ORDER alone — "only a human can decide what happened to
real food" — so it stays `preparing`, the tracker reads the order and therefore
says "being cooked now" for as long as the problem lasts, and the failure is
visible only to somebody watching the console.

⚠️ AND THE MESSAGE DECIDES NOTHING, because `_give_up` decided nothing.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.delivery import registry
from app.delivery.base import CourierError
from app.delivery.fake import FakeCourier
from app.delivery.dispatcher import MAX_ATTEMPTS, DeliveryDispatcher
from app.models.delivery import DeliveryStatus
from app.models.notification import Notification, NotificationKind
from app.models.order import OrderStatus


def _only(monkeypatch, courier):
    monkeypatch.setattr(registry, "build_courier", lambda account: courier)


async def _notices(db) -> list[Notification]:
    return list(
        (
            await db.execute(
                select(Notification).where(
                    Notification.kind == NotificationKind.order_undeliverable
                )
            )
        ).scalars().all()
    )


@pytest.fixture
def refusing(monkeypatch):
    """A courier that will quote but never book."""

    class _Broken(FakeCourier):
        async def book(self, quote, *, reference, items=None):
            raise CourierError("no riders in this area")

    return _Broken()


async def _exhaust(db, dispatcher, acct):
    for _ in range(MAX_ATTEMPTS):
        # The circuit breaker would retire the courier before the attempt cap;
        # this file is about what happens AT the cap.
        acct.consecutive_failures = 0
        acct.circuit_open_until = None
        await db.commit()
        await dispatcher.drain_once()


async def test_the_diner_is_told_when_nobody_will_carry_it(
    db, sessions, restaurant, account, order, delivery, monkeypatch, refusing
):
    """⚠️ THE GAP THIS CLOSES. Everything `_give_up` did was true, correct and
    completely invisible to the person waiting for the food."""
    acct = await account(restaurant)
    placed = await order(restaurant)
    row = await delivery(placed)
    _only(monkeypatch, refusing)

    await _exhaust(db, DeliveryDispatcher(sessions), acct)

    await db.refresh(row)
    assert row.status is DeliveryStatus.failed

    notices = await _notices(db)
    assert len(notices) == 1
    assert notices[0].order_code == placed.code
    assert notices[0].diner_wa_id == placed.diner_wa_id
    assert restaurant.name in notices[0].body


async def test_it_says_nothing_about_money(
    db, sessions, restaurant, account, order, delivery, monkeypatch, refusing
):
    """⚠️ `slow_order_warning` CAN SAY "you haven't been charged" BECAUSE
    NOTHING WAS. With diner payments on, this order IS paid for, and a
    reassurance that is false is worse than none."""
    acct = await account(restaurant)
    await delivery(await order(restaurant))
    _only(monkeypatch, refusing)

    await _exhaust(db, DeliveryDispatcher(sessions), acct)

    body = (await _notices(db))[0].body.lower()
    assert "charge" not in body
    assert "refund" not in body
    assert "₹" not in body


async def test_it_does_not_announce_a_decision_nobody_made(
    db, sessions, restaurant, account, order, delivery, monkeypatch, refusing
):
    """⚠️ `_give_up` REFUSES TO DECIDE — "only a human can decide what happened
    to real food". A message saying the order is cancelled would be the system
    making the call it just declined to make."""
    acct = await account(restaurant)
    placed = await order(restaurant)
    _only(monkeypatch, refusing)
    await delivery(placed)

    await _exhaust(db, DeliveryDispatcher(sessions), acct)

    body = (await _notices(db))[0].body.lower()
    assert "cancel" not in body
    # And the order itself is genuinely untouched.
    await db.refresh(placed)
    assert placed.status is OrderStatus.preparing


async def test_a_second_failed_dispatch_does_not_ping_them_again(
    db, sessions, restaurant, account, order, delivery, monkeypatch, refusing
):
    """⚠️ `deliveries` IS ONE ROW PER ATTEMPT, so a retry for the same order
    reaches `_give_up` a second time. `event_key` is the arbiter, and the
    savepoint is what stops the expected duplicate rolling back the tick."""
    acct = await account(restaurant)
    placed = await order(restaurant)
    _only(monkeypatch, refusing)
    dispatcher = DeliveryDispatcher(sessions)

    await delivery(placed)
    await _exhaust(db, dispatcher, acct)
    # A human, or an operator, sends it round again.
    await delivery(placed)
    await _exhaust(db, dispatcher, acct)

    assert len(await _notices(db)) == 1


async def test_the_failed_delivery_is_still_recorded(
    db, sessions, restaurant, account, order, delivery, monkeypatch, refusing
):
    """The notice must not become the thing that swallows the failure: the
    savepoint exists precisely so the `failed` write beside it survives."""
    acct = await account(restaurant)
    placed = await order(restaurant)
    row = await delivery(placed)
    _only(monkeypatch, refusing)

    await _exhaust(db, DeliveryDispatcher(sessions), acct)

    await db.refresh(row)
    assert row.status is DeliveryStatus.failed
    assert "no riders in this area" in row.last_error
    assert row.attempts == MAX_ATTEMPTS


async def test_a_demo_order_never_reaches_a_real_phone(
    db, sessions, restaurant, account, order, delivery, monkeypatch, refusing
):
    """⚠️ `app/orders/sla.py` EXCLUDES DEMO ORDERS FROM EVERY SWEEP, and a
    rehearsal must not put a real message on a real phone."""
    acct = await account(restaurant)
    placed = await order(restaurant, is_demo=True)
    await delivery(placed)
    _only(monkeypatch, refusing)

    await _exhaust(db, DeliveryDispatcher(sessions), acct)

    assert await _notices(db) == []


async def test_a_successful_dispatch_says_nothing(
    db, sessions, restaurant, account, order, delivery, monkeypatch
):
    """The ordinary path is still silent — the tracker shows it."""
    acct = await account(restaurant)
    await delivery(await order(restaurant))
    _only(monkeypatch, FakeCourier())

    await DeliveryDispatcher(sessions).drain_once()
    assert acct is not None

    assert await _notices(db) == []
