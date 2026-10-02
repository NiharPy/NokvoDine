"""Portions on the ordering path: spending them, refusing without them, giving
them back.

THE TEST THAT MATTERS MOST IS `test_two_placements_cannot_both_win_the_last_portion`.
Everything else here would pass against the read-modify-write implementation
this feature deliberately does not use —

    item = await db.get(MenuItem, id)
    if item.portions_remaining >= qty:
        item.portions_remaining -= qty

— which oversells exactly when it hurts, on a busy service, and is correct in
every single-threaded test anybody would think to write. So that one runs two
real sessions over a file-backed database and asserts that one of them loses.

The second-most-important is `test_a_refused_order_leaves_the_counter_alone`:
portions are spent inside the order's transaction, which is what makes a
refusal traceless. An implementation that committed the decrement separately
would leak a portion on every refused order, and the dish would sell out with
nothing to show for it.
"""

from __future__ import annotations

import asyncio

import pytest
from sqlalchemy import func, select

from app.cart.errors import MenuItemUnavailable, NotEnoughPortions
from app.cart.service import CartService
from app.menu import inventory
from app.models.inventory import InventoryMovement, MovementReason
from app.models.menu import MenuItem
from app.models.order import CancelledBy, OrderStatus
from app.orders.admission import Refusal
from app.orders.service import NotAdmissible, OrderService

from tests.cart.conftest import DINER


@pytest.fixture
def orders(db):
    return OrderService(db)


@pytest.fixture
def carts(db):
    return CartService(db)


async def _prep(db, item: MenuItem, portions: int) -> None:
    """Declare a prep the way the console does, ledger included."""
    await inventory.set_prep(db, item, portions, actor="owner")
    await db.commit()


async def _counter(db, item_id: int) -> int | None:
    return (
        await db.execute(
            select(MenuItem.portions_remaining).where(MenuItem.id == item_id)
        )
    ).scalar_one()


async def _movements(db, item_id: int) -> list[InventoryMovement]:
    rows = await db.execute(
        select(InventoryMovement)
        .where(InventoryMovement.menu_item_id == item_id)
        .order_by(InventoryMovement.id)
    )
    return list(rows.scalars().all())


async def _stock_cart(carts, restaurant, menu, diner=DINER):
    """Over the ₹200 minimum: 1 biryani (320) + 2 naan (120) = 440."""
    await carts.add_item(restaurant.id, diner, menu["chicken_biryani"].id, 1)
    await carts.add_item(restaurant.id, diner, menu["butter_naan"].id, 2)


# ----------------------------------------------------------------- untracked


async def test_an_untracked_menu_sells_exactly_as_before(
    orders, carts, db, restaurant, menu
):
    """⚠️ THE REGRESSION GUARD FOR EVERY EXISTING RESTAURANT.

    Not one dish in this fixture has portions set, which is the state of every
    row on the platform the day this ships. The order must place, and nothing
    may be written to the ledger — a `sale` row for an untracked dish would
    mean the feature had started counting for kitchens that never asked.
    """
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    assert order.status is OrderStatus.new
    assert await _counter(db, menu["chicken_biryani"].id) is None
    total = (
        await db.execute(select(func.count()).select_from(InventoryMovement))
    ).scalar_one()
    assert total == 0


# ------------------------------------------------------------------- spending


async def test_placing_an_order_spends_portions_and_names_the_order(
    orders, carts, db, restaurant, menu
):
    biryani = menu["chicken_biryani"]
    await _prep(db, biryani, 10)
    await _stock_cart(carts, restaurant, menu)

    order = await orders.place_order(restaurant.id, DINER)

    assert await _counter(db, biryani.id) == 9
    sale = (await _movements(db, biryani.id))[-1]
    assert sale.reason is MovementReason.sale
    assert (sale.delta, sale.balance_after) == (-1, 9)
    # ⚠️ THE LEDGER'S WHOLE VALUE IS THAT A SALE IS TRACEABLE. Without the
    # order id, "where did my 40 go" is answerable only as "somewhere".
    assert sale.order_id == order.id
    assert sale.actor == "system"


async def test_the_last_portion_switches_the_dish_off(
    orders, carts, db, restaurant, menu
):
    """"When the portions are done, the item gets turned off" — the feature, in
    one assertion. Note what is NOT here: no change to the chat layer, the
    catalog syncer or the admission gate was needed to make this visible to a
    diner, because `available=False` was already a state they all handle."""
    biryani = menu["chicken_biryani"]
    await _prep(db, biryani, 1)
    await _stock_cart(carts, restaurant, menu)

    await orders.place_order(restaurant.id, DINER)

    await db.refresh(biryani)
    assert biryani.portions_remaining == 0
    assert biryani.available is False
    assert biryani.sold_out_at is not None


async def test_two_lines_of_one_dish_spend_one_counter(
    orders, carts, db, restaurant, menu
):
    """⚠️ THE BUG A PER-LINE RESERVATION WOULD HAVE.

    "biryani mild" and "biryani hot" are two cart lines over one counter. Each
    asking for 2 against a counter of 3 would pass separately and oversell
    between themselves, so the quantities are summed per dish before anything
    is reserved. Here the sum is 3, which exactly empties the dish.
    """
    biryani = menu["chicken_biryani"]
    await _prep(db, biryani, 3)
    await carts.add_item(restaurant.id, DINER, biryani.id, 2, {"spice": "mild"})
    await carts.add_item(restaurant.id, DINER, biryani.id, 1, {"spice": "hot"})

    await orders.place_order(restaurant.id, DINER)

    await db.refresh(biryani)
    assert biryani.portions_remaining == 0
    assert biryani.available is False
    # ONE movement for the dish, not one per line — the reservation is per
    # counter, and so is its record.
    sales = [m for m in await _movements(db, biryani.id) if m.reason is MovementReason.sale]
    assert len(sales) == 1
    assert sales[0].delta == -3


# ------------------------------------------------------------------- refusals


async def test_a_sold_out_dish_is_refused_by_the_existing_gate(
    orders, carts, db, restaurant, menu
):
    """A dish emptied to 0 is `available=False`, so the refusal that already
    existed catches it — with its own sentence, unchanged."""
    biryani = menu["chicken_biryani"]
    await carts.add_item(restaurant.id, DINER, biryani.id, 1)
    await carts.add_item(restaurant.id, DINER, menu["butter_naan"].id, 2)
    await _prep(db, biryani, 0)

    with pytest.raises(NotAdmissible) as excinfo:
        await orders.place_order(restaurant.id, DINER)

    assert excinfo.value.admission.refusal is Refusal.unavailable_items
    assert "went off the menu" in str(excinfo.value)


async def test_a_shortfall_names_the_number(orders, carts, db, restaurant, menu):
    """"Not enough" leaves a diner guessing. The count and the action are both
    in the sentence, because this is relayed verbatim to WhatsApp."""
    biryani = menu["chicken_biryani"]
    await carts.add_item(restaurant.id, DINER, biryani.id, 5)
    # Prepped AFTER the cart was filled, so the cart-time check cannot catch
    # it — which is the real-world case: a cart goes stale while a kitchen
    # recounts.
    await _prep(db, biryani, 2)

    with pytest.raises(NotAdmissible) as excinfo:
        await orders.place_order(restaurant.id, DINER)

    message = str(excinfo.value)
    assert excinfo.value.admission.refusal is Refusal.short_portions
    assert "2 portions of Chicken Biryani left, not 5" in message
    assert "Adjust the quantity" in message


async def test_a_refused_order_leaves_the_counter_alone(
    orders, carts, db, restaurant, menu
):
    """⚠️ WHY THE RESERVATION LIVES INSIDE THE ORDER'S TRANSACTION.

    The naan is reserved before the biryani's shortfall is discovered, so a
    reservation that committed separately would spend a naan on an order that
    was never placed — and a dish would sell out with nothing to show for it.
    Rolling back is what makes "a refusal leaves no trace" true for portions
    as well as for the gate above it.
    """
    biryani = menu["chicken_biryani"]
    naan = menu["butter_naan"]
    await carts.add_item(restaurant.id, DINER, naan.id, 2)
    await carts.add_item(restaurant.id, DINER, biryani.id, 5)
    await _prep(db, naan, 20)
    await _prep(db, biryani, 2)

    # ⚠️ IDS CAPTURED BEFORE THE REFUSAL, BECAUSE A ROLLBACK EXPIRES THE WHOLE
    # IDENTITY MAP — `place_order` says so to its callers in as many words, and
    # touching `naan.id` afterwards is a lazy load outside the async context
    # that surfaces as MissingGreenlet rather than as the assertion. This test
    # is a caller, and it obeys the same contract everything else does.
    naan_id, biryani_id, rid = naan.id, biryani.id, restaurant.id

    with pytest.raises(NotAdmissible):
        await orders.place_order(restaurant.id, DINER)

    assert await _counter(db, naan_id) == 20
    assert await _counter(db, biryani_id) == 2
    # And no sale was ledgered for either: nothing happened, so the ledger says
    # nothing happened.
    for item_id in (naan_id, biryani_id):
        assert [
            m for m in await _movements(db, item_id) if m.reason is MovementReason.sale
        ] == []

    # The cart is still there to be fixed, which is what the sentence invites.
    cart = await carts.get_cart(rid, DINER)
    assert cart is not None and len(cart.items) == 2


# ------------------------------------------------------------- the cart's half


async def test_the_cart_refuses_early_and_relays_as_unavailable(
    carts, db, restaurant, menu
):
    """⚠️ `NotEnoughPortions` SUBCLASSES `MenuItemUnavailable` SO EVERY EXISTING
    RELAY WORKS UNCHANGED. The assertion on the base class is the point: four
    callers already catch it, and a sibling class would have been one missed
    `except` away from a 500 where a sentence belonged."""
    biryani = menu["chicken_biryani"]
    await _prep(db, biryani, 2)

    with pytest.raises(MenuItemUnavailable) as excinfo:
        await carts.add_item(restaurant.id, DINER, biryani.id, 5)

    assert isinstance(excinfo.value, NotEnoughPortions)
    assert "Only 2 portions of Chicken Biryani left" in str(excinfo.value)


async def test_adding_one_at_a_time_cannot_outrun_the_counter(
    carts, db, restaurant, menu
):
    """The cart-time check is against the total the LINE would reach, not the
    increment — otherwise "add one more", three times, walks past a counter
    that "add three" is refused by."""
    biryani = menu["chicken_biryani"]
    await _prep(db, biryani, 2)

    await carts.add_item(restaurant.id, DINER, biryani.id, 1)
    await carts.add_item(restaurant.id, DINER, biryani.id, 1)
    with pytest.raises(NotEnoughPortions):
        await carts.add_item(restaurant.id, DINER, biryani.id, 1)


# --------------------------------------------------------------- giving back


async def test_a_cancellation_before_acceptance_restores_and_reopens(
    orders, carts, db, restaurant, menu
):
    biryani = menu["chicken_biryani"]
    await _prep(db, biryani, 1)
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    await db.refresh(biryani)
    assert biryani.available is False  # sold out by that order

    await orders.cancel(restaurant.id, order.code, by=CancelledBy.diner)

    await db.refresh(biryani)
    assert biryani.portions_remaining == 1
    # Back on the menu, because the counter is what took it off.
    assert biryani.available is True
    assert biryani.sold_out_at is None

    restock = (await _movements(db, biryani.id))[-1]
    assert restock.reason is MovementReason.restock
    assert (restock.delta, restock.order_id) == (1, order.id)


async def test_a_cancellation_after_acceptance_keeps_the_portions_spent(
    orders, carts, db, restaurant, menu
):
    """⚠️ THE CONSERVATIVE HALF, AND THE DELIBERATE LOSS.

    Once a kitchen has accepted, the rice is in the pan. Crediting the counter
    then would offer a diner food that does not exist — the phone call this
    whole feature exists to prevent — so an order cancelled while cooking keeps
    its portions spent. `accepted_at IS NULL` is the test, the same line the
    SLA sweeper uses to decide what it may touch.
    """
    biryani = menu["chicken_biryani"]
    await _prep(db, biryani, 4)
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    await orders.set_status(restaurant.id, order.code, OrderStatus.preparing)
    await orders.set_status(restaurant.id, order.code, OrderStatus.cancelled)

    assert await _counter(db, biryani.id) == 3
    assert [
        m for m in await _movements(db, biryani.id) if m.reason is MovementReason.restock
    ] == []


async def test_a_restock_does_not_override_a_pull(
    orders, carts, db, restaurant, menu
):
    """⚠️ THE FAILURE `sold_out_at` EXISTS TO PREVENT.

    An owner pulls a bad batch by hand. A diner's unplaced order is then
    cancelled, restoring a portion. Without the column, the restock cannot tell
    its own decision from the owner's and puts the bad batch back on the menu —
    which is a diner served food somebody deliberately withdrew.
    """
    biryani = menu["chicken_biryani"]
    await _prep(db, biryani, 5)
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    # The owner pulls it by hand: available off, and NO `sold_out_at`, which is
    # exactly what `PATCH /api/menu/items/{id}` writes.
    biryani.available = False
    biryani.sold_out_at = None
    await db.commit()

    await orders.cancel(restaurant.id, order.code, by=CancelledBy.diner)

    await db.refresh(biryani)
    # The portion came back — that is just arithmetic, and honest.
    assert biryani.portions_remaining == 5
    # The dish did NOT. The owner's decision stands.
    assert biryani.available is False


async def test_an_untracked_dish_is_not_credited_by_a_cancellation(
    orders, carts, db, restaurant, menu
):
    """A dish whose counter was switched off between the sale and the
    cancellation has no counter to credit, and inventing one from the refund
    would start tracking a dish nobody asked to track."""
    biryani = menu["chicken_biryani"]
    await _prep(db, biryani, 5)
    await _stock_cart(carts, restaurant, menu)
    order = await orders.place_order(restaurant.id, DINER)

    await inventory.set_prep(db, biryani, None, actor="owner")
    await db.commit()

    await orders.cancel(restaurant.id, order.code, by=CancelledBy.diner)

    assert await _counter(db, biryani.id) is None


# ----------------------------------------------------------- the real race


async def test_two_placements_cannot_both_win_the_last_portion(
    sqlite_file_db, restaurant_in, menu_in
):
    """⚠️ THE TEST THE WHOLE DESIGN EXISTS FOR.

    Two sessions, one file-backed database, one portion. A read-modify-write
    implementation passes every other test in this file and fails this one:
    both reads see 1 remaining, both pass the check, both write 0, and two
    diners are promised the same plate of food.

    `app/menu/inventory.py:reserve` spends it in a single guarded UPDATE and
    reads `rowcount` as the verdict, so the database evaluates the test and the
    write as one operation. Exactly one placement may survive, and the loser
    must be told something true.
    """
    _, session_factory = sqlite_file_db
    item_id = menu_in["chicken_biryani"]

    async with session_factory() as session:
        item = await session.get(MenuItem, item_id)
        await inventory.set_prep(session, item, 1, actor="owner")
        await session.commit()

    async def replica(diner: str):
        async with session_factory() as session:
            await CartService(session).add_item(restaurant_in, diner, item_id, 1)
            return await OrderService(session).place_order(restaurant_in, diner)

    results = await asyncio.gather(
        replica("919111111111"), replica("919222222222"), return_exceptions=True
    )

    placed = [r for r in results if not isinstance(r, BaseException)]
    assert len(placed) == 1, f"exactly one order may win the last portion, got {results}"

    refused = [r for r in results if isinstance(r, BaseException)]
    assert len(refused) == 1
    # And the loser is told the truth rather than handed a 500.
    assert isinstance(refused[0], NotAdmissible)

    async with session_factory() as session:
        assert await _counter(session, item_id) == 0
        item = await session.get(MenuItem, item_id)
        assert item.available is False
        # ⚠️ ONE SALE, NOT TWO. The refused placement rolled back, so the
        # ledger still sums to the counter even after a lost race.
        sales = [
            m for m in await _movements(session, item_id)
            if m.reason is MovementReason.sale
        ]
        assert len(sales) == 1


# -------------------------------------------- the two paths that bypass set_status
#
# ⚠️ **THE GAP THAT WOULD HAVE SHIPPED.** `SLASweeper._auto_cancel` and
# `_expire_unpaid` both end orders WITHOUT going through
# `OrderService.set_status` — deliberately, because they stamp `cancelled_by` in
# the same write and hold row locks. So a restore wired only into `set_status`
# never fires for an order nobody answered, which is the commonest way an order
# dies overnight: a kitchen that misses five orders opens the next morning to
# dishes switched off for meals it never cooked.
#
# `SLASweeper._refund_cancelled` records exactly this trap for refunds, one
# layer down, in as many words. Both halves get a test.


async def test_an_sla_auto_cancel_gives_the_portions_back(
    db, sessions, restaurant, menu
):
    from datetime import UTC, datetime, timedelta

    from app.models.order import Order, OrderItem
    from app.orders.sla import SLASweeper

    biryani = menu["chicken_biryani"]
    await _prep(db, biryani, 4)

    restaurant.acceptance_sla_minutes = 20
    await db.commit()

    # Placed, then spent, then left unanswered past the SLA. Built directly
    # rather than through `place_order` so the clock can be moved back.
    now = datetime.now(UTC)
    order = Order(
        restaurant_id=restaurant.id,
        code="ND900001",
        diner_wa_id=DINER,
        status=OrderStatus.new,
        subtotal_paise=64000,
        tax_paise=3200,
        delivery_paise=0,
        total_paise=67200,
        is_demo=False,
        created_at=now - timedelta(minutes=25),
    )
    order.items = [
        OrderItem(
            menu_item_id=biryani.id, name="Chicken Biryani", price_paise=32000, qty=2
        )
    ]
    db.add(order)
    await db.commit()
    await db.refresh(order)
    await inventory.reserve(db, {biryani.id: 2}, order_id=order.id)
    await db.commit()
    assert await _counter(db, biryani.id) == 2

    result = await SLASweeper(sessions).sweep_once()
    assert result["cancelled"] == 1

    await db.refresh(biryani)
    assert biryani.portions_remaining == 4
    restock = (await _movements(db, biryani.id))[-1]
    assert restock.reason is MovementReason.restock
    assert (restock.delta, restock.order_id) == (2, order.id)


async def test_an_expired_unpaid_checkout_gives_the_portions_back(
    db, sessions, restaurant, menu
):
    """An even clearer case: a `pending_payment` order was never visible to the
    kitchen at all, so nothing was ever cooked. Its portions have been held
    since placement by somebody who walked away from a checkout."""
    from datetime import UTC, datetime, timedelta

    from app.models.order import Order, OrderItem
    from app.orders.sla import PAYMENT_WINDOW_MINUTES, SLASweeper

    biryani = menu["chicken_biryani"]
    await _prep(db, biryani, 1)

    now = datetime.now(UTC)
    order = Order(
        restaurant_id=restaurant.id,
        code="ND900002",
        diner_wa_id=DINER,
        status=OrderStatus.pending_payment,
        subtotal_paise=32000,
        tax_paise=1600,
        delivery_paise=0,
        total_paise=33600,
        is_demo=False,
        created_at=now - timedelta(minutes=PAYMENT_WINDOW_MINUTES + 5),
    )
    order.items = [
        OrderItem(
            menu_item_id=biryani.id, name="Chicken Biryani", price_paise=32000, qty=1
        )
    ]
    db.add(order)
    await db.commit()
    await db.refresh(order)
    await inventory.reserve(db, {biryani.id: 1}, order_id=order.id)
    await db.commit()

    await db.refresh(biryani)
    assert biryani.available is False  # that checkout sold the dish out

    result = await SLASweeper(sessions).sweep_once()
    assert result["expired"] == 1

    await db.refresh(biryani)
    assert biryani.portions_remaining == 1
    # And back on the menu, because the counter is what took it off.
    assert biryani.available is True
    assert biryani.sold_out_at is None
