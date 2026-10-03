"""OrderService: durability, transactionality, and the events it emits.

The test that matters most is `test_a_failed_outbox_write_leaves_no_order`. The
entire architecture rests on the order row and the outbox row being one atomic
unit — if they can come apart, the system either loses events or announces
orders that do not exist, and every other guarantee here is decoration.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.cart.service import CartService
from app.models.order import Order, OrderItem, OrderStatus
from app.models.outbox import OutboxEvent, OutboxStatus
from app.orders.events import (
    EVENT_ORDER_CANCELLED,
    EVENT_ORDER_PLACED,
    EVENT_ORDER_STATUS_CHANGED,
)
from app.cart.service import DELIVERY_PLATFORM_FEE_PAISE
from app.orders import service
from app.orders.service import (
    BelowMinimum,
    EmptyCart,
    InvalidTransition,
    OrderNotFound,
    OrderService,
)

from tests.cart.conftest import DINER, OTHER_DINER


@pytest.fixture
def orders(db):
    return OrderService(db)


@pytest.fixture
def carts(db):
    return CartService(db)


async def _stock_cart(carts, restaurant, menu, diner=DINER):
    """A cart over the ₹200 minimum: 1 biryani (320) + 2 naan (120) = 440."""
    await carts.add_item(restaurant.id, diner, menu["chicken_biryani"].id, 1)
    await carts.add_item(restaurant.id, diner, menu["butter_naan"].id, 2)


# ------------------------------------------------------------------ placement
async def test_placing_an_order_persists_it(orders, carts, restaurant, menu):
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    assert order.code.startswith("ND") and len(order.code) == 9
    assert order.status is OrderStatus.new
    assert order.subtotal_paise == 44000
    assert order.tax_paise == 2200
    # ⚠️ NO DELIVERY CHARGE ON AN ADDRESSLESS ORDER (README §146). `place_order`
    # takes `address=None` here, as `POST /api/diner/order` and the stdlib demo
    # do, and the kitchen's fee is per kilometre — there is no journey to price,
    # and inventing a distance to bill is the one thing that must not happen.
    # The WhatsApp paths always have an address; see
    # `tests/cart/test_delivery_quote.py`.
    assert order.delivery_paise == 0
    assert order.service_paise == DELIVERY_PLATFORM_FEE_PAISE
    assert order.total_paise == 46200 + DELIVERY_PLATFORM_FEE_PAISE
    assert {i.name for i in order.items} == {"Chicken Biryani", "Butter Naan"}


async def test_totals_come_from_cartservice_not_a_second_implementation(
    orders, carts, restaurant, menu
):
    await _stock_cart(carts, restaurant, menu)
    cart = await carts.get_cart(restaurant.id, DINER)
    expected = await carts.calculate_totals(cart, restaurant.id)

    order = await orders.place_order(restaurant.id, DINER)
    assert order.total_paise == expected.total_paise
    assert order.tax_paise == expected.tax_paise


async def test_order_lines_are_price_snapshots(orders, carts, db, restaurant, menu):
    """A later menu price change must not rewrite a placed bill."""
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)
    original = order.total_paise

    menu["chicken_biryani"].price_paise = 99900
    await db.commit()
    await db.refresh(order)
    assert order.total_paise == original


async def test_placing_closes_the_cart(orders, carts, restaurant, menu):
    await _stock_cart(carts, restaurant, menu)
    await orders.place_order(restaurant.id, DINER)
    assert await carts.get_cart(restaurant.id, DINER) is None


async def test_a_second_checkout_of_the_same_cart_is_impossible(
    orders, carts, restaurant, menu
):
    """The cart closes in the same transaction, so there is no double-order window."""
    await _stock_cart(carts, restaurant, menu)
    await orders.place_order(restaurant.id, DINER)
    with pytest.raises(EmptyCart):
        await orders.place_order(restaurant.id, DINER)


async def test_an_empty_cart_cannot_be_ordered(orders, restaurant):
    with pytest.raises(EmptyCart):
        await orders.place_order(restaurant.id, DINER)


async def test_below_the_minimum_is_refused_with_the_shortfall(
    orders, carts, restaurant, menu
):
    await carts.add_item(restaurant.id, DINER, menu["butter_naan"].id, 1)  # 6000
    with pytest.raises(BelowMinimum) as caught:
        await orders.place_order(restaurant.id, DINER)
    assert caught.value.short_paise == 20000 - 6000


async def test_the_minimum_can_be_waived_explicitly(orders, carts, restaurant, menu):
    await carts.add_item(restaurant.id, DINER, menu["butter_naan"].id, 1)
    order = await orders.place_order(restaurant.id, DINER, allow_below_minimum=True)
    assert order.subtotal_paise == 6000


async def test_two_diners_get_independent_orders(orders, carts, restaurant, menu):
    await _stock_cart(carts, restaurant, menu, DINER)
    await carts.add_item(restaurant.id, OTHER_DINER, menu["gulab_jamun"].id, 3)

    mine = await orders.place_order(restaurant.id, DINER)
    theirs = await orders.place_order(
        restaurant.id, OTHER_DINER, allow_below_minimum=True
    )
    assert mine.code != theirs.code
    assert mine.diner_wa_id == DINER and theirs.diner_wa_id == OTHER_DINER


# ------------------------------------------------------- THE core invariant
async def test_a_failed_outbox_write_leaves_no_order(
    orders, carts, db, restaurant, menu, monkeypatch
):
    """Order rows and the event are one atomic unit, or the design is a lie.

    If these can come apart, the system either loses events silently or
    announces orders that do not exist. Nothing else in this file matters if
    this test does not hold.
    """
    await _stock_cart(carts, restaurant, menu)
    # Capture ids BEFORE the failure. A rollback expires every instance in the
    # session, so touching `restaurant.id` afterwards would itself do IO and
    # raise MissingGreenlet — masking what we are actually asserting.
    restaurant_id = restaurant.id

    import app.orders.service as service_module

    def explode(*_args, **_kwargs):
        raise RuntimeError("outbox unavailable")

    monkeypatch.setattr(service_module, "order_placed", explode)

    with pytest.raises(RuntimeError):
        await orders.place_order(restaurant_id, DINER)

    assert (await db.execute(select(func.count()).select_from(Order))).scalar() == 0
    assert (await db.execute(select(func.count()).select_from(OrderItem))).scalar() == 0
    assert (
        await db.execute(select(func.count()).select_from(OutboxEvent))
    ).scalar() == 0
    # And the cart survives, so the diner can simply try again.
    assert await carts.get_cart(restaurant_id, DINER) is not None


# ---------------------------------------------------------------- the events
async def test_placing_emits_one_pending_event(orders, carts, db, restaurant, menu):
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    events = (await db.execute(select(OutboxEvent))).scalars().all()
    assert len(events) == 1
    event = events[0]
    assert event.event_type == EVENT_ORDER_PLACED
    assert event.status is OutboxStatus.pending
    assert event.aggregate_id == order.code
    assert event.restaurant_id == restaurant.id
    # Partition key is the restaurant, so its events stay ordered on the hub.
    assert event.partition_key == str(restaurant.id)


async def test_the_envelope_is_versioned_and_complete(orders, carts, db, restaurant, menu):
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)
    event = (await db.execute(select(OutboxEvent))).scalars().one()

    envelope = event.envelope()
    assert set(envelope) == {
        "event_id", "event_type", "schema_version", "occurred_at",
        "restaurant_id", "aggregate_type", "aggregate_id", "payload",
    }
    assert envelope["schema_version"] == 1
    payload = envelope["payload"]
    assert payload["order_code"] == order.code
    assert payload["total_paise"] == 46200 + DELIVERY_PLATFORM_FEE_PAISE
    assert payload["item_count"] == 3
    assert len(payload["items"]) == 2
    # Money stays integer paise all the way onto the wire.
    for value in (payload["subtotal_paise"], payload["tax_paise"], payload["total_paise"]):
        assert isinstance(value, int) and not isinstance(value, bool)


async def test_every_event_id_is_unique(orders, carts, db, restaurant, menu):
    for diner in (DINER, OTHER_DINER):
        await carts.add_item(restaurant.id, diner, menu["chicken_biryani"].id, 1)
        await orders.place_order(restaurant.id, diner, allow_below_minimum=True)

    ids = [e.event_id for e in (await db.execute(select(OutboxEvent))).scalars().all()]
    assert len(ids) == len(set(ids)) == 2


# ------------------------------------------------------------------ lifecycle
async def test_status_change_emits_both_states(orders, carts, db, restaurant, menu):
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    await orders.set_status(restaurant.id, order.code, OrderStatus.completed)
    events = (await db.execute(select(OutboxEvent).order_by(OutboxEvent.id))).scalars().all()
    assert [e.event_type for e in events] == [
        EVENT_ORDER_PLACED,
        EVENT_ORDER_STATUS_CHANGED,
    ]
    assert events[1].payload["previous_status"] == "new"
    assert events[1].payload["status"] == "completed"


async def test_cancelling_emits_a_cancellation_event(orders, carts, db, restaurant, menu):
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    await orders.cancel(restaurant.id, order.code)
    events = (await db.execute(select(OutboxEvent).order_by(OutboxEvent.id))).scalars().all()
    assert events[-1].event_type == EVENT_ORDER_CANCELLED


async def test_a_completed_order_cannot_be_cancelled(orders, carts, restaurant, menu):
    """Without a transition table, an out-of-order event rewrites history."""
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)
    await orders.set_status(restaurant.id, order.code, OrderStatus.completed)

    with pytest.raises(InvalidTransition):
        await orders.cancel(restaurant.id, order.code)


async def test_setting_the_same_status_twice_is_idempotent(
    orders, carts, db, restaurant, menu
):
    """The console can double-tap without emitting two events."""
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)
    await orders.set_status(restaurant.id, order.code, OrderStatus.completed)
    await orders.set_status(restaurant.id, order.code, OrderStatus.completed)

    events = (await db.execute(select(OutboxEvent))).scalars().all()
    assert len(events) == 2  # placed + one status change


async def test_orders_are_tenant_scoped(orders, carts, restaurant, other_restaurant, menu):
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    with pytest.raises(OrderNotFound):
        await orders.get(other_restaurant.id, order.code)
    with pytest.raises(OrderNotFound):
        await orders.cancel(other_restaurant.id, order.code)


# ------------------------------------------------------------- the code space
#
# `_code()` was six digits — 10**6 codes, globally unique, for rows that are
# never deleted. These pin the properties that made that a bug, so a future
# "let's shorten the code" change has to argue with a test rather than with a
# comment.


def test_code_space_is_large_enough_to_never_collide_in_practice():
    """The whole point of the widening: collisions must be negligible at a
    million orders, not certain.

    10**6 was smaller than the number of orders this table is meant to hold —
    at a million rows every possible code is taken and no retry can succeed.
    """
    assert len(service._ALPHABET) == 32
    space = len(service._ALPHABET) ** service._CODE_SYMBOLS
    assert space > 30_000_000_000

    # Collision probability per insert is rows/space. At a million orders the
    # old space was 100%; this must be under one in ten thousand.
    assert 1_000_000 / space < 0.0001


def test_codes_avoid_symbols_that_are_misread_aloud():
    """I/1, L/1, O/0 confusions, and U. A diner reads this code down a phone."""
    for symbol in "ILOU":
        assert symbol not in service._ALPHABET


def test_codes_keep_the_ND_prefix_agent_matches_on():
    """`agent.py` picks a tapped order code with `startswith("ND")`."""
    codes = [service._code() for _ in range(200)]
    assert all(c.startswith("ND") for c in codes)
    assert all(len(c) == 2 + service._CODE_SYMBOLS for c in codes)
    # Drawn from the alphabet, and actually varying.
    assert all(set(c[2:]) <= set(service._ALPHABET) for c in codes)
    assert len(set(codes)) == len(codes)


async def test_a_colliding_code_still_produces_an_order(
    orders, carts, restaurant, menu, monkeypatch
):
    """A collision costs a retry, not the diner's dinner.

    Forced rather than waited for: at 32**7 a natural collision will not happen
    inside a test suite, which is the point of the widening but would also mean
    this path was never exercised.
    """
    await _stock_cart(carts, restaurant, menu)
    first = await orders.place_order(restaurant.id, DINER)
    # Read now, not after. The retry's rollback expires every instance in the
    # session — including this one, which the retry never touched — and an
    # expired attribute access does IO. That is the hazard `place_order`
    # documents for its callers, and this test is one.
    first_id, first_code = first.id, first.code
    restaurant_id = restaurant.id

    # The next placement mints the SAME code once, then a fresh one.
    minted = iter([first_code, "NDZZZZZZZ"])
    monkeypatch.setattr(service, "_code", lambda: next(minted))

    await _stock_cart(carts, restaurant, menu, diner=OTHER_DINER)
    second = await orders.place_order(restaurant_id, OTHER_DINER)

    assert second.code == "NDZZZZZZZ"
    assert second.id != first_id


async def test_a_non_collision_integrity_error_is_not_retried(
    orders, carts, restaurant, menu, monkeypatch
):
    """Retrying a real constraint failure hides it behind a recursion error.

    The old handler retried EVERY IntegrityError, so a bad foreign key was
    re-attempted as though it were a dice roll.
    """
    from sqlalchemy.exc import IntegrityError

    await _stock_cart(carts, restaurant, menu)

    calls = 0
    real_commit = orders._db.commit

    async def failing_commit():
        nonlocal calls
        calls += 1
        raise IntegrityError(
            "INSERT INTO orders", {}, Exception("FOREIGN KEY constraint failed")
        )

    monkeypatch.setattr(orders._db, "commit", failing_commit)

    with pytest.raises(IntegrityError):
        await orders.place_order(restaurant.id, DINER)

    # Attempted exactly once — not retried, not recursed.
    assert calls == 1


# ------------------------------------------------- the diner's cancel window
#
# ⚠️ **`_ALLOWED` SAYS WHAT AN ORDER MAY DO, NOT WHO MAY ASK.** A restaurant
# cancels from `preparing` all day, so `preparing -> cancelled` is a legal
# transition — which means the diner's narrower window cannot be expressed as
# a transition rule and has to be carried by the caller.
#
# The race this guards is worth stating plainly: the diner is shown a Cancel
# button, takes a few seconds to confirm, and in those seconds the kitchen taps
# Accept. `split_on_accept` has then already sent the restaurant its share. If
# the cancel still lands, NOKVO refunds a diner for an order it has already
# paid out on, and nothing in the system says so.
async def test_a_diner_cannot_cancel_once_the_kitchen_has_accepted(
    orders, carts, restaurant, menu
):
    from app.orders.lifecycle import DINER_CANCELLABLE_FROM

    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)
    await orders.set_status(restaurant.id, order.code, OrderStatus.preparing)

    with pytest.raises(InvalidTransition):
        await orders.cancel(
            restaurant.id, order.code, only_from=DINER_CANCELLABLE_FROM
        )

    fresh = await orders.get(restaurant.id, order.code)
    assert fresh.status is OrderStatus.preparing, "the refusal must not half-write"


async def test_a_restaurant_may_still_cancel_from_preparing(
    orders, carts, restaurant, menu
):
    """The same transition, without the window. Proves `only_from` narrowed one
    caller rather than the lifecycle — a kitchen that runs out mid-cook must
    still be able to stop."""
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)
    await orders.set_status(restaurant.id, order.code, OrderStatus.preparing)

    cancelled = await orders.cancel(restaurant.id, order.code)
    assert cancelled.status is OrderStatus.cancelled


async def test_the_window_permits_a_cancel_before_acceptance(
    orders, carts, restaurant, menu
):
    from app.orders.lifecycle import DINER_CANCELLABLE_FROM

    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    cancelled = await orders.cancel(
        restaurant.id, order.code, only_from=DINER_CANCELLABLE_FROM
    )
    assert cancelled.status is OrderStatus.cancelled
