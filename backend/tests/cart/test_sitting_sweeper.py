"""The backstop under the staff Close button.

⚠️ **MOST OF THESE TEST THAT IT DOES NOTHING.** The sweeper's dangerous
direction is closing a table where people are still eating — that destroys a
shared cart and cancels a round they were about to pay for — so each source of
"activity" gets a test proving it holds the sitting open. Only two tests here
check that it closes anything.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.core.config import settings
from app.dine_in import sittings
from app.dine_in.sweeper import SittingSweeper
from app.models.cart import Cart, CartStatus
from app.models.table import RestaurantTable, TableSitting, TableSittingMember

pytestmark = pytest.mark.asyncio

DINER = "919000000001"
OTHER = "919000000002"


def _ago(minutes: int) -> datetime:
    return datetime.now(UTC) - timedelta(minutes=minutes)


async def _table(db, restaurant, *, code="TBLK7M2P", label="7"):
    row = RestaurantTable(restaurant_id=restaurant.id, label=label, code=code)
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def _sitting(db, restaurant, table, *, opened_minutes_ago: int):
    row = TableSitting(
        restaurant_id=restaurant.id,
        table_id=table.id,
        opened_at=_ago(opened_minutes_ago),
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


def _sweeper(sessions):
    return SittingSweeper(sessions, idle_seconds=0.0)


async def _age_everything(db, sitting_id: int, order_id: int) -> None:
    """Push every source `_last_activity` reads back past the cutoff.

    ⚠️ **RAW UPDATES, AND `Cart.updated_at` IS WHY.** It carries
    `onupdate=_now`, so any ORM write to the cart — including the one that sets
    it — stamps it with the current time and the table is never idle. §200's
    four sources of activity are exactly four ways to accidentally keep a
    sitting alive in a test.
    """
    from sqlalchemy import text

    when = _ago(400)
    await db.execute(
        text("UPDATE carts SET updated_at = :when WHERE table_sitting_id = :s"),
        {"when": when, "s": sitting_id},
    )
    await db.execute(
        text("UPDATE orders SET created_at = :when WHERE id = :o"),
        {"when": when, "o": order_id},
    )
    await db.execute(
        text(
            "UPDATE table_sitting_members SET joined_at = :when "
            "WHERE sitting_id = :s"
        ),
        {"when": when, "s": sitting_id},
    )
    await db.commit()


# --------------------------------------------------------------- it closes


async def test_a_sitting_idle_for_hours_is_closed(db, sessions, restaurant):
    table = await _table(db, restaurant)
    sitting = await _sitting(db, restaurant, table, opened_minutes_ago=400)

    result = await _sweeper(sessions).sweep_once()

    assert result["closed"] == 1
    await db.refresh(sitting)
    assert sitting.closed_at is not None
    # ⚠️ NO `closed_by_user_id`. A sweeper is not a person, and recording one
    # would put a staff member's name on something they did not do.
    assert sitting.closed_by_user_id is None


async def test_closing_frees_the_diner_to_order_delivery_again(
    db, sessions, restaurant
):
    """⚠️ **THE WHOLE REASON THIS LOOP EXISTS**, in §190's words: "a diner seated
    at a sitting nobody closed can never order delivery again". The seating row
    is what `get_cart` reads, so the test is that the row is gone."""
    table = await _table(db, restaurant)
    sitting = await _sitting(db, restaurant, table, opened_minutes_ago=400)
    db.add(
        TableSittingMember(
            sitting_id=sitting.id,
            restaurant_id=restaurant.id,
            diner_wa_id=DINER,
            joined_at=_ago(400),
        )
    )
    await db.commit()

    assert await sittings.seated_at(db, restaurant.id, DINER) == sitting.id

    await _sweeper(sessions).sweep_once()

    assert await sittings.seated_at(db, restaurant.id, DINER) is None


# ------------------------------------------------- it leaves live tables alone


async def test_a_recently_opened_sitting_is_left_alone(db, sessions, restaurant):
    table = await _table(db, restaurant)
    sitting = await _sitting(db, restaurant, table, opened_minutes_ago=10)

    assert (await _sweeper(sessions).sweep_once())["closed"] == 0

    await db.refresh(sitting)
    assert sitting.closed_at is None


async def test_a_late_arrival_holds_the_table_open(db, sessions, restaurant):
    """A long meal where somebody joined recently is not idle, however old the
    sitting is."""
    table = await _table(db, restaurant)
    sitting = await _sitting(db, restaurant, table, opened_minutes_ago=400)
    db.add(
        TableSittingMember(
            sitting_id=sitting.id,
            restaurant_id=restaurant.id,
            diner_wa_id=OTHER,
            joined_at=_ago(5),
        )
    )
    await db.commit()

    assert (await _sweeper(sessions).sweep_once())["closed"] == 0

    await db.refresh(sitting)
    assert sitting.closed_at is None


async def test_a_cart_touched_recently_holds_the_table_open(
    db, sessions, restaurant
):
    """⚠️ THE CASE `opened_at` ALONE WOULD GET WRONG. Four friends ordering for
    three hours have an old sitting and a cart edited a minute ago."""
    table = await _table(db, restaurant)
    sitting = await _sitting(db, restaurant, table, opened_minutes_ago=400)
    cart = Cart(
        restaurant_id=restaurant.id,
        diner_wa_id="",
        table_sitting_id=sitting.id,
        status=CartStatus.active,
        currency="INR",
        created_at=_ago(400),
        updated_at=_ago(2),
    )
    db.add(cart)
    await db.commit()

    assert (await _sweeper(sessions).sweep_once())["closed"] == 0

    await db.refresh(sitting)
    assert sitting.closed_at is None


async def test_an_old_cart_does_not_hold_the_table_open(db, sessions, restaurant):
    """The other direction, so the test above is not passing for the wrong
    reason."""
    table = await _table(db, restaurant)
    sitting = await _sitting(db, restaurant, table, opened_minutes_ago=400)
    db.add(
        Cart(
            restaurant_id=restaurant.id,
            diner_wa_id="",
            table_sitting_id=sitting.id,
            status=CartStatus.active,
            currency="INR",
            created_at=_ago(400),
            updated_at=_ago(390),
        )
    )
    await db.commit()

    assert (await _sweeper(sessions).sweep_once())["closed"] == 1


# ------------------------------------------------------------------- safety


async def test_it_is_idempotent_across_ticks(db, sessions, restaurant):
    """Two replicas, or one loop and a staff tap. `close()` is locked and
    `closed_at` makes the second pass a no-op."""
    table = await _table(db, restaurant)
    await _sitting(db, restaurant, table, opened_minutes_ago=400)

    sweeper = _sweeper(sessions)
    assert (await sweeper.sweep_once())["closed"] == 1
    assert (await sweeper.sweep_once())["closed"] == 0
    assert sweeper.closed_count == 1


async def test_a_closed_sitting_is_never_reconsidered(db, sessions, restaurant):
    table = await _table(db, restaurant)
    sitting = await _sitting(db, restaurant, table, opened_minutes_ago=400)
    sitting.closed_at = _ago(300)
    await db.commit()

    assert (await _sweeper(sessions).sweep_once())["closed"] == 0


async def test_the_batch_caps_one_tick(db, sessions, restaurant):
    """⚠️ A TICK THAT FINDS TWO HUNDRED ABANDONED TABLES IS A BUG REPORT, not a
    batch to grind through silently."""
    for n in range(4):
        table = await _table(db, restaurant, code=f"TBLK7M2{n}", label=f"T{n}")
        await _sitting(db, restaurant, table, opened_minutes_ago=400)

    sweeper = SittingSweeper(sessions, idle_seconds=0.0, batch_size=2)

    assert (await sweeper.sweep_once())["closed"] == 2
    assert (await sweeper.sweep_once())["closed"] == 2
    assert (await sweeper.sweep_once())["closed"] == 0


async def test_the_timeout_is_configurable(db, sessions, restaurant, monkeypatch):
    """⚠️ AND IT IS NOT `ordering_idle_reset_minutes`, WHICH IS 15. §190 said to
    model this on that setting and meant the pattern, not the number — fifteen
    minutes closes a table between courses."""
    from app.core.config import settings as live

    assert live.dine_in_sitting_idle_minutes == 180
    assert live.ordering_idle_reset_minutes == 15

    table = await _table(db, restaurant)
    sitting = await _sitting(db, restaurant, table, opened_minutes_ago=30)

    assert (await _sweeper(sessions).sweep_once())["closed"] == 0

    monkeypatch.setattr(
        "app.dine_in.sweeper.settings.dine_in_sitting_idle_minutes", 20
    )
    assert (await _sweeper(sessions).sweep_once())["closed"] == 1

    await db.refresh(sitting)
    assert sitting.closed_at is not None


async def test_the_sweeper_leaves_a_table_that_still_owes(
    db, sessions, restaurant, menu, monkeypatch
):
    """⚠️ **THE THREE-HOUR TIMER WOULD HAVE WRITTEN OFF A SERVED DINNER (§205).**

    `dine_in_sitting_idle_minutes` is 180 because "a long meal plus lingering"
    is the shape it must not interrupt — and a long meal is exactly a table with
    food on it and nobody typing. Before §205 that was safe: an unpaid round had
    never been cooked, so cancelling it cost a diner nothing. Now it has been
    eaten.

    So the sweeper skips, counts, and says so. Closing stale sittings is a
    convenience; writing off a real bill to deliver it is not a trade this loop
    may make on its own.
    """
    from app.cart.service import CartService
    from app.models.order import OrderStatus
    from app.orders import payments as pay
    from app.orders.service import OrderService

    monkeypatch.setattr(pay, "enabled", lambda restaurant: True)
    # §230: the tab is a per-restaurant column now, and it defaults ON — this
    # line was `monkeypatch.setattr(settings, "dine_in_running_tab", True)`
    # and is kept as an explicit premise rather than inherited from a default.
    restaurant.dine_in_running_tab = True


    table = await _table(db, restaurant)
    sitting = await _sitting(db, restaurant, table, opened_minutes_ago=400)
    db.add(
        TableSittingMember(
            sitting_id=sitting.id,
            restaurant_id=restaurant.id,
            diner_wa_id=DINER,
            joined_at=_ago(400),
        )
    )
    await db.commit()

    carts = CartService(db)
    await carts.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    served = await OrderService(db).place_order(restaurant.id, DINER)
    assert served.table_sitting_id == sitting.id
    # Placed long enough ago that `_last_activity` agrees this table is idle.
    await _age_everything(db, sitting.id, served.id)

    result = await _sweeper(sessions).sweep_once()

    assert result == {"closed": 0, "cancelled": 0, "owing": 1}
    await db.refresh(sitting)
    await db.refresh(served)
    assert sitting.closed_at is None, "a table that owes stays open"
    assert served.status is OrderStatus.new, "and its food is never cancelled"


async def test_a_settled_table_is_swept_normally(
    db, sessions, restaurant, menu, monkeypatch
):
    """The other half: the refusal is about money owed, not about having
    ordered. Once the tab is paid the sweeper does exactly what §200 built."""
    from datetime import UTC, datetime

    from app.cart.service import CartService
    from app.orders import payments as pay
    from app.orders.service import OrderService

    monkeypatch.setattr(pay, "enabled", lambda restaurant: True)
    # §230: the tab is a per-restaurant column now, and it defaults ON — this
    # line was `monkeypatch.setattr(settings, "dine_in_running_tab", True)`
    # and is kept as an explicit premise rather than inherited from a default.
    restaurant.dine_in_running_tab = True


    table = await _table(db, restaurant)
    sitting = await _sitting(db, restaurant, table, opened_minutes_ago=400)
    db.add(
        TableSittingMember(
            sitting_id=sitting.id,
            restaurant_id=restaurant.id,
            diner_wa_id=DINER,
            joined_at=_ago(400),
        )
    )
    await db.commit()

    carts = CartService(db)
    await carts.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    served = await OrderService(db).place_order(restaurant.id, DINER)
    served.paid_at = datetime.now(UTC)
    await db.commit()
    await _age_everything(db, sitting.id, served.id)

    result = await _sweeper(sessions).sweep_once()

    assert result["closed"] == 1
    assert result["owing"] == 0
    await db.refresh(sitting)
    assert sitting.closed_at is not None
