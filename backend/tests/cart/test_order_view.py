"""The order view: two buttons, a tappable menu, and exactly one flow.

What this pins, in the words of the request that produced it: the order shows
*Place order* and *Edit cart*; adding is a menu list rather than another turn;
and Place order is the only control that opens a WhatsApp Flow.
"""

import pytest
from sqlalchemy import select

from app.api import webhooks
from app.cart.service import CartService
from app.models.whatsapp import ChannelProvider
from app.chat import render
from app.models.order import Order
from tests.cart.conftest import DINER
from tests.cart.test_flow_dispatch import chat, send  # noqa: F401
from tests.channels.test_webhooks import envelope


async def tap_row(row_id, *, wamid="wamid.ROW"):
    """A LIST row selection, which arrives as `list_reply`, not `button_reply`."""
    body = envelope("flow-phone", "Chosen", wamid)
    message = body["entry"][0]["changes"][0]["value"]["messages"][0]
    message["from"] = DINER
    message.update(type="interactive", interactive={
        "type": "list_reply", "list_reply": {"id": row_id, "title": "Chosen"},
    })
    await webhooks.handle_inbound(body, ChannelProvider.gupshup)


def controls(payload):
    return [
        b["reply"]["title"] for b in payload["interactive"]["action"]["buttons"]
    ]


def rows(payload):
    return [
        row
        for section in payload["interactive"]["action"]["sections"]
        for row in section["rows"]
    ]


@pytest.fixture
async def cart(db, restaurant, menu):
    """A cart at a kitchen that does NOT offer collection.

    ⚠️ PINNED SINCE §179 MOVED THE DEFAULT TO `both`. Every assertion in this
    file is about the two controls a plain cart shows — `Place order` and
    `Refresh order` — and a kitchen offering `both` shows the mode question
    there instead. Leaning on the fixture default meant this file quietly
    changed subject the day the default did. The `both` layout has its own
    test: `test_takeaway.py:test_a_kitchen_offering_both_asks_on_the_cart`.
    """
    from app.models.restaurant import FulfilmentModes

    restaurant.fulfilment_modes = FulfilmentModes.delivery_only
    await db.commit()
    return await CartService(db).add_item(
        restaurant.id, DINER, menu["chicken_biryani"].id, 2
    )


async def test_the_order_offers_place_order_refresh_and_a_menu_list(chat, cart):  # noqa: F811
    await send("show my cart")
    summary, listing = chat.recorder.sent

    # Editing lives inside the checkout flow now, so a separate "Edit cart"
    # would be a second door to the same room. Starting over is not.
    assert controls(summary) == ["Place order", "Refresh order"]
    assert summary["interactive"]["type"] == "button"

    # The third button became a message the diner can act on directly.
    assert listing["interactive"]["type"] == "list"
    assert listing["interactive"]["action"]["button"] == "Add items"
    assert rows(listing), "the menu list came back empty"


async def test_adding_from_the_list_costs_one_action_and_no_flow(
    chat, cart, db, restaurant, menu  # noqa: F811
):
    """THE POINT OF THE CHANGE. Tap a dish, it is in the cart. No round trip."""
    await send("show my cart")
    listing = chat.recorder.sent[1]
    naan = next(r for r in rows(listing) if r["title"] == menu["butter_naan"].name)
    chat.recorder.sent.clear()

    await tap_row(naan["id"])

    lines, _ = await webhooks.navigation.CartNavigation(db)._view(
        restaurant.id, DINER
    )
    assert menu["butter_naan"].name in {line.name for line in lines}
    # One diner action, and nothing asked them to fill in a form.
    assert all(
        m.get("interactive", {}).get("type") != "flow" for m in chat.recorder.sent
    )


async def test_place_order_is_the_only_control_that_opens_a_flow(
    chat, cart, db, restaurant  # noqa: F811
):
    await send("show my cart")
    assert all(
        m.get("interactive", {}).get("type") != "flow" for m in chat.recorder.sent
    )
    chat.recorder.sent.clear()

    await send("Place order", button=render.CHECKOUT, wamid="wamid.PLACE")

    assert any(
        m.get("interactive", {}).get("type") == "flow" for m in chat.recorder.sent
    ), "Place order did not open the checkout flow"
    # Opening it is not placing it — that waits for the confirmation.
    assert (await db.execute(select(Order))).scalars().all() == []


async def test_below_the_minimum_there_is_no_place_order(
    chat, db, restaurant, menu  # noqa: F811
):
    restaurant.minimum_order_paise = 500_000
    await db.commit()
    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 1)

    await send("show my cart")
    summary, listing = chat.recorder.sent

    # ⚠️ NO "PLACE ORDER", BUT STILL "REFRESH ORDER" — below the minimum is
    # exactly where somebody wants to start again.
    assert controls(summary) == ["Refresh order"]
    assert rows(listing)


async def test_a_padded_list_stops_claiming_to_be_a_ranking(
    chat, db, restaurant, menu  # noqa: F811
):
    """⚠️ `composer.py`'s rule, enforced on this surface.

    The section is headed "Ordered most..." only when every row came from the
    ranking. One dish of real history plus nine off the menu is a menu, and
    calling it a ranking would be a claim the data does not support.
    """
    await CartService(db).add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    await send("show my cart")
    listing = chat.recorder.sent[1]
    title = listing["interactive"]["action"]["sections"][0]["title"]
    assert title == "More on the menu"
