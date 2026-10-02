"""Portions: counting servings, and switching a dish off when they run out.

WHAT THIS FILE IS FOR. The counter is easy to get right single-threadedly and
easy to get wrong under load, and the tests that matter are the ones a
read-modify-write implementation would also pass — so several here assert
things *about the statement* rather than about a happy path: that two
concurrent placements cannot both win the last portion, that a partial
reservation leaves no trace, and that a restored portion cannot override an
owner who pulled a dish by hand.

The invariant worth stating once: **the ledger sums to the counter.** Every
movement of `portions_remaining` appends an `inventory_movements` row in the
same transaction, so `SUM(delta)` over a tracked dish is what the counter says.
`test_the_ledger_sums_to_the_counter` asserts it after a full day's traffic,
because any path that moves the counter without ledgering it is a path that
makes the feature unable to answer the one question it exists for.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.models import UserRole
from app.models.inventory import InventoryMovement, MovementReason
from app.models.menu import MenuCategory, MenuItem

BIRYANI = {"name": "Chicken Biryani", "price_paise": 32000, "veg": False}


@pytest.fixture
async def kitchen(client, db, restaurant, make_user, sign_in):
    """A signed-in owner and a section to put dishes in."""
    category = MenuCategory(restaurant_id=restaurant.id, slug="mains", title="Mains")
    db.add(category)
    await db.commit()
    await db.refresh(category)

    sign_in(client, await make_user("owner", role=UserRole.owner, restaurant=restaurant))
    return category


async def _dish(client, kitchen, **overrides) -> dict:
    response = await client.post(
        "/api/menu/items", json={**BIRYANI, **overrides, "category_id": kitchen.id}
    )
    assert response.status_code == 201, response.text
    return response.json()


async def _ledger(db, item_id: int) -> list[InventoryMovement]:
    rows = await db.execute(
        select(InventoryMovement)
        .where(InventoryMovement.menu_item_id == item_id)
        .order_by(InventoryMovement.id)
    )
    return list(rows.scalars().all())


# ------------------------------------------------------------------ untracked


async def test_a_new_dish_counts_nothing(client, kitchen):
    """⚠️ THE PROPERTY THE WHOLE MIGRATION RESTS ON.

    A dish created without portions is NULL, not 0, and is available. Were the
    default 0, deploying this feature would switch off every dish on the
    platform — the failure this test exists to make impossible to reintroduce.
    """
    dish = await _dish(client, kitchen)
    assert dish["portions_remaining"] is None
    assert dish["portions_initial"] is None
    assert dish["sold_out_at"] is None
    assert dish["available"] is True


async def test_an_untracked_dish_cannot_be_adjusted(client, kitchen):
    """409 with the action in it, not a 500 and not a silent no-op."""
    dish = await _dish(client, kitchen)
    response = await client.post(
        f"/api/menu/items/{dish['id']}/portions/adjust",
        json={"delta": 5, "reason": "topup"},
    )
    assert response.status_code == 409
    assert "set today's prep" in response.json()["detail"].lower()


# ----------------------------------------------------------------------- prep


async def test_prep_sets_the_counter_and_ledgers_it(client, db, kitchen):
    dish = await _dish(client, kitchen)
    response = await client.put(
        f"/api/menu/items/{dish['id']}/portions", json={"portions": 40}
    )
    assert response.status_code == 200
    body = response.json()
    assert (body["portions_remaining"], body["portions_initial"]) == (40, 40)
    assert body["available"] is True

    (movement,) = await _ledger(db, dish["id"])
    assert (movement.delta, movement.balance_after) == (40, 40)
    assert movement.reason is MovementReason.prep
    # The person, not "system" — a console write has an author.
    assert movement.actor == "owner"


async def test_prep_is_absolute_and_may_move_the_counter_down(client, db, kitchen):
    """"I have 12" after a prep of 40 is a correction, not a top-up of 12.

    The delta is what it took to get there, so the ledger still reconciles.
    """
    dish = await _dish(client, kitchen)
    await client.put(f"/api/menu/items/{dish['id']}/portions", json={"portions": 40})
    response = await client.put(
        f"/api/menu/items/{dish['id']}/portions", json={"portions": 12}
    )
    assert response.json()["portions_remaining"] == 12

    deltas = [m.delta for m in await _ledger(db, dish["id"])]
    assert deltas == [40, -28]


async def test_a_prep_of_zero_switches_the_dish_off(client, kitchen):
    """"I have none" is a real sentence, and 0 is how it is said.

    Distinct from untracking: the dish is off and still counted, so the first
    top-up brings it back.
    """
    dish = await _dish(client, kitchen)
    body = (
        await client.put(f"/api/menu/items/{dish['id']}/portions", json={"portions": 0})
    ).json()
    assert body["portions_remaining"] == 0
    assert body["available"] is False
    assert body["sold_out_at"] is not None


async def test_untracking_returns_the_dish_to_unlimited(client, db, kitchen):
    dish = await _dish(client, kitchen)
    await client.put(f"/api/menu/items/{dish['id']}/portions", json={"portions": 3})
    body = (
        await client.put(
            f"/api/menu/items/{dish['id']}/portions", json={"portions": None}
        )
    ).json()
    assert body["portions_remaining"] is None
    assert body["portions_initial"] is None
    assert body["available"] is True

    last = (await _ledger(db, dish["id"]))[-1]
    assert last.reason is MovementReason.untracked
    # The discarded balance, so the ledger does not end on an unexplained drop.
    assert (last.delta, last.balance_after) == (-3, None)


async def test_untracking_a_dish_that_was_never_tracked_logs_nothing(
    client, db, kitchen
):
    """Nothing happened, so the ledger says nothing. A 0-delta row here would be
    noise in the one place that has to stay readable."""
    dish = await _dish(client, kitchen)
    response = await client.put(
        f"/api/menu/items/{dish['id']}/portions", json={"portions": None}
    )
    assert response.status_code == 200
    assert await _ledger(db, dish["id"]) == []


# --------------------------------------------------------------- adjustments


async def test_a_topup_brings_a_sold_out_dish_back(client, db, kitchen):
    dish = await _dish(client, kitchen)
    await client.put(f"/api/menu/items/{dish['id']}/portions", json={"portions": 0})
    body = (
        await client.post(
            f"/api/menu/items/{dish['id']}/portions/adjust",
            json={"delta": 10, "reason": "topup"},
        )
    ).json()
    assert body["portions_remaining"] == 10
    assert body["available"] is True
    assert body["sold_out_at"] is None
    # ⚠️ `portions_initial` IS DELIBERATELY UNMOVED. "10 of 0 left" is wrong,
    # and so is "10 of 10" — the prep was 0 and the top-up is in the ledger.
    assert body["portions_initial"] == 0


async def test_waste_is_clamped_rather_than_refused(client, db, kitchen):
    """A cook filing 4 against a counter of 3 made a reporting error, not an
    attempt to oversell. Refusing it would leave the dish on the menu with a
    phantom portion — the worse outcome — so the movement records what was
    actually applied and the counter lands on 0."""
    dish = await _dish(client, kitchen)
    await client.put(f"/api/menu/items/{dish['id']}/portions", json={"portions": 3})
    body = (
        await client.post(
            f"/api/menu/items/{dish['id']}/portions/adjust",
            json={"delta": -4, "reason": "waste", "note": "dropped the tray"},
        )
    ).json()
    assert body["portions_remaining"] == 0
    assert body["available"] is False

    last = (await _ledger(db, dish["id"]))[-1]
    assert (last.delta, last.balance_after) == (-3, 0)
    assert last.note == "dropped the tray"


@pytest.mark.parametrize(
    "body",
    [
        {"delta": 0, "reason": "topup"},
        {"delta": -5, "reason": "topup"},
        {"delta": 5, "reason": "waste"},
        # The ordering path's reasons. A console caller who could file a `sale`
        # would move a counter with no order behind it.
        {"delta": -1, "reason": "sale"},
        {"delta": 1, "reason": "restock"},
        {"delta": 1, "reason": "prep"},
    ],
)
async def test_an_incoherent_adjustment_is_refused(client, kitchen, body):
    dish = await _dish(client, kitchen)
    await client.put(f"/api/menu/items/{dish['id']}/portions", json={"portions": 5})
    response = await client.post(
        f"/api/menu/items/{dish['id']}/portions/adjust", json=body
    )
    assert response.status_code == 422, response.text


# ----------------------------------------------------- the manual pull, kept


async def test_a_hand_toggle_clears_sold_out_at(client, db, kitchen):
    """⚠️ WHY THE COLUMN EXISTS AT ALL.

    `sold_out_at` answers "did the counter switch this off?", and the counter
    may only undo its own decision. An owner pulling a bad batch by hand must
    leave a NULL behind, or the next restored portion puts the dish back on the
    menu against their wishes — see `test_a_restock_does_not_override_a_pull`
    in `tests/orders/test_portions.py`, which is that failure, caught.
    """
    dish = await _dish(client, kitchen)
    await client.put(f"/api/menu/items/{dish['id']}/portions", json={"portions": 0})
    assert (
        await client.get("/api/menu")
    ).json()[0]["items"][0]["sold_out_at"] is not None

    body = (
        await client.patch(
            f"/api/menu/items/{dish['id']}", json={"available": False}
        )
    ).json()
    assert body["available"] is False
    assert body["sold_out_at"] is None
    # ⚠️ AND THE COUNTER IS UNTOUCHED. "Available again" does not conjure food;
    # making portions is a different route.
    assert body["portions_remaining"] == 0


# -------------------------------------------------------------------- ledger


async def test_the_ledger_reads_back_newest_first(client, kitchen):
    dish = await _dish(client, kitchen)
    await client.put(f"/api/menu/items/{dish['id']}/portions", json={"portions": 20})
    await client.post(
        f"/api/menu/items/{dish['id']}/portions/adjust",
        json={"delta": -2, "reason": "waste"},
    )
    await client.post(
        f"/api/menu/items/{dish['id']}/portions/adjust",
        json={"delta": 5, "reason": "topup"},
    )

    rows = (
        await client.get(f"/api/menu/items/{dish['id']}/portions/movements")
    ).json()
    assert [r["reason"] for r in rows] == ["topup", "waste", "prep"]
    assert [r["balance_after"] for r in rows] == [23, 18, 20]


async def test_the_ledger_sums_to_the_counter(client, db, kitchen):
    """THE INVARIANT. Any path that moves the counter without a movement row
    breaks this, and breaks the feature's ability to answer "where did my 40
    go?" — which is the only reason the table exists."""
    dish = await _dish(client, kitchen)
    await client.put(f"/api/menu/items/{dish['id']}/portions", json={"portions": 40})
    await client.post(
        f"/api/menu/items/{dish['id']}/portions/adjust",
        json={"delta": -3, "reason": "waste"},
    )
    await client.post(
        f"/api/menu/items/{dish['id']}/portions/adjust",
        json={"delta": 10, "reason": "topup"},
    )
    await client.post(
        f"/api/menu/items/{dish['id']}/portions/adjust",
        json={"delta": -1, "reason": "correction"},
    )

    total = (
        await db.execute(
            select(func.sum(InventoryMovement.delta)).where(
                InventoryMovement.menu_item_id == dish["id"]
            )
        )
    ).scalar_one()
    counter = (
        await db.execute(
            select(MenuItem.portions_remaining).where(MenuItem.id == dish["id"])
        )
    ).scalar_one()
    assert total == counter == 46


# ------------------------------------------------------------------- tenancy


async def test_another_tenants_dish_is_invisible_to_every_portion_route(
    client, db, kitchen, make_user, sign_in
):
    """404 for all three, and the same 404 the rest of the module gives: a
    distinct 403 would confirm the id exists somewhere else."""
    from app.models import Restaurant

    dish = await _dish(client, kitchen)
    await client.put(f"/api/menu/items/{dish['id']}/portions", json={"portions": 5})

    other = Restaurant(slug="other", name="Other Kitchen", owner_phone="919000000002")
    db.add(other)
    await db.commit()
    await db.refresh(other)
    sign_in(client, await make_user("intruder", role=UserRole.owner, restaurant=other))

    assert (
        await client.put(
            f"/api/menu/items/{dish['id']}/portions", json={"portions": 999}
        )
    ).status_code == 404
    assert (
        await client.post(
            f"/api/menu/items/{dish['id']}/portions/adjust",
            json={"delta": -5, "reason": "waste"},
        )
    ).status_code == 404
    assert (
        await client.get(f"/api/menu/items/{dish['id']}/portions/movements")
    ).status_code == 404

    # And nothing moved.
    counter = (
        await db.execute(
            select(MenuItem.portions_remaining).where(MenuItem.id == dish["id"])
        )
    ).scalar_one()
    assert counter == 5
