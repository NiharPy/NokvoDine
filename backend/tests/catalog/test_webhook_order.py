"""A catalog order arriving through the real inbound handler.

The unit tests drive `CatalogOrderIntake` directly. This drives
`handle_inbound` with the envelope a provider actually delivers, which is what
proves the branch is reachable — an `order` message used to fall through
`message_text()` and be dropped, and nothing but this would notice if it
started doing so again.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.api import webhooks
from app.cart.service import CartService
from app.catalog.intake import CONFIRM_ID, OPTION_PREFIX
from app.models.messaging import MessageStatus, ProcessedMessage
from app.models.order import Order
from app.models.whatsapp import (
    ChannelProvider,
    ConnectionStatus,
    WhatsAppAccount,
)

async def _make_group(db, restaurant, item):
    """A required spice-level group, the shape the migration creates."""
    from app.cart.options import groups_for
    from app.models.menu_option import MenuOption, MenuOptionGroup

    group = MenuOptionGroup(
        restaurant_id=restaurant.id, menu_item_id=item.id,
        title="Spice level", min_select=1, max_select=1,
    )
    db.add(group)
    await db.commit()
    await db.refresh(group)
    for order_, name in enumerate(("mild", "medium", "hot")):
        db.add(MenuOption(
            restaurant_id=restaurant.id, group_id=group.id, name=name, sort_order=order_
        ))
    await db.commit()
    return next(g for g in await groups_for(db, item.id) if g.id == group.id)


DINER = "919000000001"
PNID = "pnid-catalog"
CATALOG = "cat-spice-route"


class Recorder:
    """A channel that records instead of sending."""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, payload: dict) -> str:
        self.sent.append(payload)
        return f"wamid.OUT{len(self.sent)}"

    async def mark_read(self, message_id: str) -> None:
        return None

    def texts(self) -> str:
        out = []
        for reply in self.sent:
            if reply["type"] == "text":
                out.append(reply["text"]["body"])
            else:
                out.append(reply["interactive"].get("body", {}).get("text", ""))
        return "\n".join(out)


def envelope(message: dict) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [
            {
                "id": "waba-1",
                "changes": [
                    {
                        "field": "messages",
                        "value": {
                            "messaging_product": "whatsapp",
                            "metadata": {"phone_number_id": PNID},
                            "contacts": [{"wa_id": DINER}],
                            "messages": [message],
                        },
                    }
                ],
            }
        ],
    }


def order_message(*lines, wamid="wamid.ORDER", catalog_id=CATALOG) -> dict:
    return {
        "id": wamid,
        "from": DINER,
        "type": "order",
        "order": {
            "catalog_id": catalog_id,
            "product_items": [
                {
                    "product_retailer_id": slug,
                    "quantity": str(qty),
                    "item_price": price,
                    "currency": "INR",
                }
                for slug, qty, price in lines
            ],
        },
    }


def button_message(button_id: str, title: str, wamid="wamid.BTN") -> dict:
    return {
        "id": wamid,
        "from": DINER,
        "type": "interactive",
        "interactive": {
            "type": "button_reply",
            "button_reply": {"id": button_id, "title": title},
        },
    }


@pytest.fixture
def channel(monkeypatch, sessions):
    """Point the webhook at our session factory and a recording channel."""
    recorder = Recorder()
    monkeypatch.setattr(webhooks, "SessionLocal", sessions)

    async def _provider_for(db, restaurant_id):
        return recorder

    monkeypatch.setattr(webhooks.registry, "provider_for", _provider_for)
    return recorder


@pytest.fixture
async def connected(db, restaurant):
    """A live connection with a catalog, so orders resolve and are guarded."""
    account = WhatsAppAccount(
        restaurant_id=restaurant.id,
        provider=ChannelProvider.gupshup,
        status=ConnectionStatus.live,
        phone_number_id=PNID,
        catalog_id=CATALOG,
        provider_app_id="gs-1",
    )
    db.add(account)
    await db.commit()
    await db.refresh(account)
    return account


async def test_an_order_message_reaches_the_cart(
    db, restaurant, make_item, connected, channel
):
    """The branch exists and is reachable.

    Before this, `type: "order"` fell through `message_text()` and was logged
    and dropped.
    """
    await make_item("chicken_biryani", "Chicken Biryani", 32000)

    await webhooks.handle_inbound(
        envelope(order_message(("chicken_biryani", 2, "320.00"))),
        ChannelProvider.gupshup,
    )

    cart = await CartService(db).get_cart(restaurant.id, DINER)
    assert [(line.quantity, line.unit_price_paise) for line in cart.items] == [
        (2, 32000)
    ]
    assert "Chicken Biryani" in channel.texts()


async def test_the_menu_price_wins_end_to_end(
    db, restaurant, make_item, connected, channel
):
    """Through the real handler, not just the unit under test."""
    await make_item("chicken_biryani", "Chicken Biryani", 32000)

    await webhooks.handle_inbound(
        envelope(order_message(("chicken_biryani", 1, "1.00"))),
        ChannelProvider.gupshup,
    )

    cart = await CartService(db).get_cart(restaurant.id, DINER)
    assert cart.items[0].unit_price_paise == 32000
    assert "₹320" in channel.texts()


async def test_a_redelivered_order_does_not_double_the_cart(
    db, restaurant, make_item, connected, channel
):
    """Providers retry anything that is not a fast 200, and during a provider
    cutover both may deliver the same wamid."""
    await make_item("chicken_biryani", "Chicken Biryani", 32000)
    payload = envelope(order_message(("chicken_biryani", 2, "320.00")))

    await webhooks.handle_inbound(payload, ChannelProvider.gupshup)
    await webhooks.handle_inbound(payload, ChannelProvider.meta_cloud)

    cart = await CartService(db).get_cart(restaurant.id, DINER)
    assert [line.quantity for line in cart.items] == [2], "the cart was doubled"


async def test_an_order_for_an_unknown_number_is_recorded_and_dropped(
    db, restaurant, make_item, connected, channel
):
    payload = envelope(order_message(("chicken_biryani", 1, "320.00")))
    payload["entry"][0]["changes"][0]["value"]["metadata"]["phone_number_id"] = "nope"

    await webhooks.handle_inbound(payload, ChannelProvider.gupshup)

    row = (
        await db.execute(
            select(ProcessedMessage).where(
                ProcessedMessage.provider_message_id == "wamid.ORDER"
            )
        )
    ).scalar_one()
    assert row.restaurant_id is None
    assert row.status is MessageStatus.ignored
    assert channel.sent == []


async def test_an_order_naming_another_catalog_is_refused_end_to_end(
    db, restaurant, make_item, connected, channel
):
    await make_item("chicken_biryani", "Chicken Biryani", 32000)

    await webhooks.handle_inbound(
        envelope(
            order_message(("chicken_biryani", 1, "320.00"), catalog_id="someone-else")
        ),
        ChannelProvider.gupshup,
    )

    assert await CartService(db).get_cart(restaurant.id, DINER) is None
    assert "different restaurant" in channel.texts()


# --------------------------------------------------------- the full journey


async def test_catalog_cart_to_placed_order(
    db, restaurant, make_item, connected, channel
):
    """Submit → spice → confirm → order, through the webhook each time.

    The point of the cart-first design: the catalog cannot carry "medium", and
    `OrderService` still runs admission control on the way out.
    """
    item = await make_item("chicken_biryani", "Chicken Biryani", 32000)
    group = await _make_group(db, restaurant, item)
    await make_item("coke", "Coke", 4000)

    # 1. the diner submits a cart from the catalog
    await webhooks.handle_inbound(
        envelope(order_message(("chicken_biryani", 2, "320.00"), ("coke", 1, "40.00"))),
        ChannelProvider.gupshup,
    )
    option_buttons = channel.sent[-1]["interactive"]["action"]["buttons"]
    assert [b["reply"]["title"] for b in option_buttons] == ["mild", "medium", "hot"]

    # 2. they answer the dish's question
    medium = group.options[1]
    await webhooks.handle_inbound(
        envelope(
            button_message(
                f"{OPTION_PREFIX}:pick:{group.id}:{medium.id}", "medium", "wamid.OPT"
            )
        ),
        ChannelProvider.gupshup,
    )
    cart = await CartService(db).get_cart(restaurant.id, DINER)
    biryani = [line for line in cart.items if line.quantity == 2][0]
    # The answer is recorded against the GROUP, by id — the vocabulary
    # `price_options` reads. A free option still costs nothing.
    assert biryani.customizations == {str(group.id): str(medium.id)}
    assert biryani.options_paise == 0

    confirm = channel.sent[-1]["interactive"]["action"]["buttons"]
    assert confirm[0]["reply"]["id"] == CONFIRM_ID

    # 3. they confirm
    await webhooks.handle_inbound(
        envelope(button_message(CONFIRM_ID, "Place order", "wamid.CONFIRM")),
        ChannelProvider.gupshup,
    )

    # `selectinload`: `Order.items` is lazy, and touching it after the query
    # would do IO outside the async context — which surfaces as MissingGreenlet
    # rather than as anything resembling the real problem.
    order = (
        await db.execute(
            select(Order)
            .where(Order.restaurant_id == restaurant.id)
            .options(selectinload(Order.items))
        )
    ).scalar_one()

    # ₹320 × 2 + ₹40 = ₹680 at MENU prices, plus 5% tax.
    assert order.subtotal_paise == 68000
    assert {(i.name, i.qty, i.price_paise, i.spice) for i in order.items} == {
        ("Chicken Biryani", 2, 32000, "medium"),
        ("Coke", 1, 4000, None),
    }
    assert order.code in channel.texts()


async def test_a_closed_kitchen_refuses_the_confirmation(
    db, restaurant, make_item, connected, channel
):
    """Admission control still applies — that is why the cart is confirmed
    rather than placed on submission."""
    await make_item("coke", "Coke", 4000)
    restaurant.accepts_orders = False
    await db.commit()

    await webhooks.handle_inbound(
        envelope(order_message(("coke", 1, "40.00"))), ChannelProvider.gupshup
    )
    await webhooks.handle_inbound(
        envelope(button_message(CONFIRM_ID, "Place order", "wamid.CONFIRM")),
        ChannelProvider.gupshup,
    )

    orders = (
        (await db.execute(select(Order).where(Order.restaurant_id == restaurant.id)))
        .scalars()
        .all()
    )
    assert orders == []
    # The refusal names the actual reason rather than being generic, and it
    # names the RESTAURANT — the specific sentence is the value of a refusal.
    said = channel.texts()
    assert "paused new orders" in said
    assert "Spice Route Kitchen" in said


async def test_a_catalog_button_never_reaches_the_router(
    db, restaurant, make_item, connected, channel, monkeypatch
):
    """`cat_spice:chicken_biryani:medium` is not language.

    If it reached `handle_message` the classifier would be asked to interpret
    an opaque id, and would bill for the privilege.
    """
    await make_item("coke", "Coke", 4000)

    async def _explode(*args, **kwargs):
        raise AssertionError("a catalog button reached the router")

    await webhooks.handle_inbound(
        envelope(order_message(("coke", 1, "40.00"))), ChannelProvider.gupshup
    )
    monkeypatch.setattr(webhooks, "handle_message", _explode)
    await webhooks.handle_inbound(
        envelope(button_message(CONFIRM_ID, "Place order", "wamid.CONFIRM")),
        ChannelProvider.gupshup,
    )
