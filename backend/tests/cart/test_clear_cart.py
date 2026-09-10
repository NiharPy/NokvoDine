"""Clearing the cart: one action, and one action back.

The design claim under test is that a cheap undo is worth more than a
confirmation. `app/cart/pipeline.py:_clear` asks "reply yes to confirm"
because clearing is "the one operation with no cheap undo" — these pin the
undo that makes the question unnecessary.
"""

import pytest
from sqlalchemy import select

from app.cart.service import CartService
from app.chat import navigation, render
from app.models.cart import Cart, CartStatus
from tests.cart.conftest import DINER
from tests.cart.test_flow_dispatch import chat, send  # noqa: F401
from tests.cart.test_order_view import rows, tap_row  # noqa: F401


@pytest.fixture
async def two_items(db, restaurant, menu):
    service = CartService(db)
    await service.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 2)
    await service.add_item(restaurant.id, DINER, menu["butter_naan"].id, 3)
    return service


def undo_id(payload):
    return payload["interactive"]["action"]["buttons"][0]["reply"]["id"]


async def lines(db, restaurant):
    view, _ = await navigation.CartNavigation(db)._view(restaurant.id, DINER)
    return {line.name: line.quantity for line in view}


async def test_clearing_takes_one_action_and_asks_nothing(
    chat, two_items, db, restaurant  # noqa: F811
):
    await send("clear my cart", wamid="wamid.CLEAR")

    assert await lines(db, restaurant) == {}
    first = chat.recorder.sent[0]
    assert "Cleared" in first["interactive"]["body"]["text"]
    # No "reply yes to confirm" anywhere — the clearing already happened.
    assert "confirm" not in str(chat.recorder.sent).lower()


async def test_undo_puts_the_whole_cart_back(
    chat, two_items, db, restaurant, menu  # noqa: F811
):
    await send("clear my cart", wamid="wamid.CLEAR")
    button = undo_id(chat.recorder.sent[0])
    chat.recorder.sent.clear()

    await send("Undo", button=button, wamid="wamid.UNDO")

    # Quantities and all, because nothing was ever deleted.
    assert await lines(db, restaurant) == {
        menu["chicken_biryani"].name: 2,
        menu["butter_naan"].name: 3,
    }


async def test_a_cleared_cart_is_closed_not_deleted(
    chat, two_items, db, restaurant  # noqa: F811
):
    """The undo is a status flip, which is why it restores prices and options."""
    await send("clear my cart", wamid="wamid.CLEAR")

    carts = (
        (
            await db.execute(
                select(Cart)
                .where(Cart.restaurant_id == restaurant.id)
                .execution_options(populate_existing=True)
            )
        )
        .scalars()
        .all()
    )
    assert [c.status for c in carts] == [CartStatus.abandoned]
    assert len(carts[0].items) == 2, "the lines were deleted, so undo is a lie"


async def test_undo_refuses_once_a_new_order_has_started(
    chat, two_items, db, restaurant, menu  # noqa: F811
):
    """⚠️ Two active carts cannot exist. Merging would be the worse answer."""
    await send("clear my cart", wamid="wamid.CLEAR")
    button = undo_id(chat.recorder.sent[0])
    await CartService(db).add_item(restaurant.id, DINER, menu["gulab_jamun"].id, 1)
    chat.recorder.sent.clear()

    await send("Undo", button=button, wamid="wamid.UNDO2")

    assert "gone for good" in str(chat.recorder.sent)
    # The new order is untouched — that is the point of refusing.
    assert await lines(db, restaurant) == {menu["gulab_jamun"].name: 1}


async def test_undo_cannot_be_aimed_at_someone_elses_cart(
    chat, two_items, db, restaurant, other_restaurant, other_menu  # noqa: F811
):
    """⚠️ The cart id comes off a button sitting in a chat history.

    It is an argument like any other, so ownership is rechecked rather than
    inferred from the fact that we once minted the button.
    """
    service = CartService(db)
    other_diner = "919999999999"
    await service.add_item(
        other_restaurant.id, other_diner, next(iter(other_menu.values())).id, 1
    )
    theirs = await service.abandon_cart(other_restaurant.id, other_diner)

    # Right cart id, wrong restaurant and wrong diner.
    assert await service.restore_cart(restaurant.id, DINER, theirs.id) is None
    # And it is still theirs to restore.
    assert await service.restore_cart(other_restaurant.id, other_diner, theirs.id) == 1


async def test_the_edit_list_offers_clearing_only_when_it_helps(
    chat, db, restaurant, menu  # noqa: F811
):
    """One line has a Remove button already; a second way to do it is a trap."""
    service = CartService(db)
    await service.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)

    await send("Edit cart", button=render.EDIT, wamid="wamid.E1")
    assert all(r["id"] != render.CLEAR for r in rows(chat.recorder.sent[0]))

    await service.add_item(restaurant.id, DINER, menu["butter_naan"].id, 1)
    chat.recorder.sent.clear()
    await send("Edit cart", button=render.EDIT, wamid="wamid.E2")
    offered = [r for r in rows(chat.recorder.sent[0]) if r["id"] == render.CLEAR]
    assert offered and "undo" in offered[0]["description"]


async def test_clearing_an_empty_cart_says_nothing_about_undo(
    chat, db, restaurant  # noqa: F811
):
    await send("clear my cart", wamid="wamid.EMPTY")
    assert "Cleared" not in str(chat.recorder.sent)
    assert "cart is empty" in str(chat.recorder.sent)
