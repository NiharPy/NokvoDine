"""What a table is told after a round, and the button that reopens the menu.

README §209. Two things §205 left wrong on the diner's side: the confirmation
was the delivery one — naming a round total as though it were the bill — and
§191's promise that "a diner wanting a SECOND ROUND gets the Flow offered again
after this one is placed" was never implemented. `table_flow.offer` was called
from one place, the scan branch.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest

from app.cart.service import CartService
from app.chat import render
from app.chat.navigation import CartNavigation, MenuNavigation
from app.core.config import settings
from app.models.table import RestaurantTable, TableSitting, TableSittingMember
from app.orders.service import OrderService

pytestmark = pytest.mark.asyncio

ALICE = "919000000001"


@pytest.fixture(autouse=True)
def flow_on(monkeypatch):
    monkeypatch.setattr(settings, "ordering_table_flow_enabled", True)


async def _seated(db, restaurant, diner=ALICE, *, account=True):
    table = RestaurantTable(restaurant_id=restaurant.id, label="Table 7", code="TBLK7M2P")
    db.add(table)
    await db.commit()
    await db.refresh(table)
    sitting = TableSitting(restaurant_id=restaurant.id, table_id=table.id)
    db.add(sitting)
    await db.commit()
    await db.refresh(sitting)
    db.add(
        TableSittingMember(
            sitting_id=sitting.id, restaurant_id=restaurant.id, diner_wa_id=diner
        )
    )
    if account:
        from app.models.whatsapp import ChannelProvider, WhatsAppAccount

        db.add(
            WhatsAppAccount(
                restaurant_id=restaurant.id,
                # ⚠️ **§231: AN ENDPOINT-BACKED FLOW NEEDS A REGISTERED KEY.** Meta
                # encrypts the exchange with whatever key the SENDING NUMBER holds, so
                # `offer` declines when there is none rather than sending a form nobody
                # can open. A row created without this column has none.
                flow_key_uploaded_at=datetime(2026, 10, 1, tzinfo=UTC),
                provider=ChannelProvider.meta_cloud,
                table_flow_id="table-flow",
                waba_id="w",
                phone_number_id="p",
            )
        )
    await db.commit()
    return table, sitting


def _body(reply: dict) -> str:
    return reply["interactive"]["body"]["text"]


async def test_a_round_is_confirmed_as_a_round_not_as_a_bill(
    db, restaurant, menu, monkeypatch
):
    """⚠️ THE DELIVERY SENTENCE IS WRONG TWICE FOR A TABLE: it names a round
    total as though it were the bill, and promises a cooking update to somebody
    who can see the kitchen from their chair."""
    from app.orders import payments as pay

    monkeypatch.setattr(pay, "enabled", lambda restaurant: True)
    # §230: the tab is a per-restaurant column now, and it defaults ON — this
    # line was `monkeypatch.setattr(settings, "dine_in_running_tab", True)`
    # and is kept as an explicit premise rather than inherited from a default.
    restaurant.dine_in_running_tab = True

    await _seated(db, restaurant)
    await CartService(db).add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)

    replies = await CartNavigation(db).place(restaurant, ALICE, None)

    body = _body(replies[0])
    assert "with the kitchen" in body
    assert "for this round" in body
    assert "Nothing to pay yet" in body
    assert "Table 7 so far" in body.replace("*", "")
    # ⚠️ AND NO PAYMENT LINK. That is the whole point of the tab: the bill
    # arrives once, when staff settle.
    assert "/api/pay/" not in body


async def test_the_running_total_is_not_claimed_when_there_is_none(
    db, restaurant, menu, monkeypatch
):
    """⚠️ **WITH THE TAB OFF — WHICH IS PRODUCTION TODAY — `sittings.tab` IS ZERO
    BY DESIGN.** Rounds are born `pending_payment`, which `OWED` excludes. A
    confirmation reading "₹0 so far" after somebody ordered ₹320 of food is
    worse than one that says nothing, so the line is dropped."""
    from app.orders import payments as pay

    monkeypatch.setattr(pay, "enabled", lambda restaurant: False)
    # §230: per restaurant now. Stated explicitly, because the column defaults
    # ON — this test is about the kitchen that charges per round.
    restaurant.dine_in_running_tab = False

    await _seated(db, restaurant)
    await CartService(db).add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)

    replies = await CartNavigation(db).place(restaurant, ALICE, None)

    body = _body(replies[0])
    assert "for this round" in body
    assert "so far" not in body
    assert "₹0" not in body


async def test_the_confirmation_carries_the_order_more_button(
    db, restaurant, menu, monkeypatch
):
    """§191's promise, as a tap."""
    from app.orders import payments as pay

    monkeypatch.setattr(pay, "enabled", lambda restaurant: True)
    # §230: the tab is a per-restaurant column now, and it defaults ON — this
    # line was `monkeypatch.setattr(settings, "dine_in_running_tab", True)`
    # and is kept as an explicit premise rather than inherited from a default.
    restaurant.dine_in_running_tab = True

    await _seated(db, restaurant)
    await CartService(db).add_item(restaurant.id, ALICE, menu["butter_naan"].id, 2)

    replies = await CartNavigation(db).place(restaurant, ALICE, None)

    buttons = replies[0]["interactive"]["action"]["buttons"]
    assert [b["reply"]["id"] for b in buttons] == [render.TABLE_MENU]
    assert buttons[0]["reply"]["title"] == "Order more"


async def test_tapping_order_more_sends_the_form_again(db, restaurant, menu):
    """⚠️ **THE GAP §191 LEFT.** `table_flow.offer` was called from exactly one
    place — the scan branch in `webhooks.py` — so a table could order once and
    then had to find the sticker again."""
    await _seated(db, restaurant)

    replies = await MenuNavigation(db).handle(restaurant, ALICE, render.TABLE_MENU)

    assert replies is not None
    params = replies[0]["interactive"]["action"]["parameters"]
    assert params["flow_cta"] == "See the menu"


async def test_a_closed_table_falls_back_to_the_ordinary_menu(
    db, restaurant, menu
):
    """⚠️ **A REPLY ID LIVES IN A CHAT FOREVER.** A diner tapping "Order more" an
    hour after staff closed the table is asking for a form that would write into
    a sitting nobody is at, so the seat is resolved fresh — §190's rule, which
    exists so a closed table stops sharing a cart."""
    from app.dine_in import sittings

    _, sitting = await _seated(db, restaurant)
    await sittings.close(db, sitting, restaurant)

    replies = await MenuNavigation(db).handle(restaurant, ALICE, render.TABLE_MENU)

    assert replies is not None
    # The chat path, not the dine-in form: a category list or the "menu isn't
    # set up" line, never an interactive flow.
    assert all(
        reply.get("interactive", {}).get("action", {}).get("parameters") is None
        for reply in replies
    )
