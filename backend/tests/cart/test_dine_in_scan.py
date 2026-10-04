"""Scanning a table's sticker, through the real webhook.

⚠️ **WHAT THESE PIN IS THAT EVERY REFUSAL IS A FALL-THROUGH.** A table code
arrives in free text the diner was free to edit, at a restaurant that may not do
dine-in, for a table that may be out of service. None of those may answer with
an error: the standard
`tests/cart/test_fulfilment_greeting.py:test_an_unknown_mode_is_ignored_rather_than_raising`
set for a diner-supplied identifier is that it still answers with something, and
the something here is the ordinary greeting.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.api import webhooks
from app.cart.service import CartService
from app.models.cart import Cart
from app.models.order import FulfilmentMode
from app.models.restaurant import FulfilmentModes
from app.models.table import RestaurantTable, TableSittingMember
from app.models.whatsapp import ChannelProvider
from tests.cart.test_flow_dispatch import chat  # noqa: F401
from tests.channels.test_webhooks import envelope

pytestmark = pytest.mark.asyncio

#: The envelope's own sender, which is also the `wa_id` its contacts name.
SCANNER = "919000000001"
CODE = "TBLK7M2P"


@pytest.fixture
async def table(db, restaurant):
    restaurant.dine_in_enabled = True
    # ⚠️ OFFERING BOTH, DELIBERATELY: a kitchen that would otherwise ASK
    # "delivery or collection?" is the only one that can prove the scan
    # answered the question. On a delivery-only kitchen the question never
    # arises and the test would pass for the wrong reason.
    restaurant.fulfilment_modes = FulfilmentModes.both
    row = RestaurantTable(restaurant_id=restaurant.id, code=CODE, label="7")
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


async def scan(text: str, *, wamid: str = "wamid.SCAN1") -> None:
    """One inbound message, through the real handler."""
    await webhooks.handle_inbound(
        envelope("flow-phone", text, wamid), ChannelProvider.gupshup
    )


# -------------------------------------------------------------- the profile


@pytest.mark.asyncio(loop_scope="function")
async def test_the_profile_name_is_matched_on_the_sender():
    """⚠️ **NOT `contacts[0]`.** The array is a list of participants and the
    payload shape does not promise an order — reading the first entry works
    until it does not, and the symptom is one diner's dish labelled with
    another's name on a shared ticket."""
    contacts = [
        {"profile": {"name": "Someone Else"}, "wa_id": "919999999999"},
        {"profile": {"name": "Nihar Meelala"}, "wa_id": SCANNER},
    ]

    assert webhooks.profile_name(contacts, SCANNER) == "Nihar Meelala"
    assert webhooks.profile_name(contacts, "910000000000") is None
    assert webhooks.profile_name([], SCANNER) is None
    assert webhooks.profile_name([{"wa_id": SCANNER}], SCANNER) is None


# ----------------------------------------------------------------- the scan


async def test_a_scan_seats_the_diner_and_answers_with_the_table(
    chat, db, restaurant, menu, table
):
    await scan(f"Hi! I'd like to order — {CODE}")

    seated = (
        await db.execute(
            select(TableSittingMember).where(
                TableSittingMember.diner_wa_id == SCANNER
            )
        )
    ).scalar_one()
    assert seated.restaurant_id == restaurant.id
    # The name Meta sent, captured at seating — nothing else in this schema
    # stores a diner's name.
    assert seated.display_name == "Nihar"

    # The table is named back, which is the confirmation the prefilled message
    # deliberately does not carry: an owner may call a table "7" or "Table 7",
    # so the bot says which one rather than echoing the diner's own words.
    assert "*7*" in chat.recorder.sent[0]["text"]["body"]


async def test_a_scan_mints_a_dine_in_cart_that_has_already_answered(
    chat, db, restaurant, menu, table
):
    """⚠️ **THE CART IS CREATED BY THE SCAN, AND §183 IS WHY.** The greeting
    asks "delivery or collection?" when nothing has answered it, and the answer
    lives on the cart — so without one, a diner sitting in the dining room
    would be asked how they want their food handed over."""
    await scan(f"table {CODE}")

    cart = (
        await db.execute(select(Cart).where(Cart.restaurant_id == restaurant.id))
    ).scalar_one()
    assert cart.fulfilment_mode is FulfilmentMode.dine_in
    assert cart.fulfilment_chosen is True
    assert cart.table_sitting_id is not None
    assert cart.diner_wa_id == "", "the table's cart, not the scanner's"

    # And no screen asks the question. `mode:` ids are what the buttons carry.
    assert not any(
        "mode:" in str(payload) for payload in chat.recorder.sent
    ), "the table answered it; asking again says the scan did not register"


async def test_the_menu_follows_the_confirmation(chat, db, restaurant, menu, table):
    """A diner who has just sat down needs something to order FROM. The
    checkout Flow is the wrong answer — it prices a cart, and theirs is
    empty — so `navigation.greeting` decides, exactly as it does for a
    first-time delivery diner."""
    await scan(f"Hi! I'd like to order — {CODE}")

    assert len(chat.recorder.sent) >= 2, "the table line, then something to order from"


# ------------------------------------------------------- every refusal falls through


@pytest.fixture
def router_reached(monkeypatch):
    """Let a non-scan message continue down the ladder, and record that it did.

    ⚠️ **"IT FELL THROUGH" IS THE PROPERTY, AND IT IS STRONGER THAN "IT
    REPLIED".** The `chat` fixture fails the test if anything reaches the LLM
    pipeline, which is right for the navigation tests it was written for and
    exactly backwards here: a message that is not a scan MUST reach the router.
    So this replaces that guard with a recorder, and the assertion becomes that
    the message got past dine-in rather than being swallowed by it.
    """
    reached: list[str] = []

    class Nothing:
        """An outcome that says nothing happened, whatever is asked of it.

        `handle_inbound` reads a dozen attributes off the pipeline's result,
        several without a default. Enumerating them here would make this fixture
        break whenever that list grows — and what it is stubbing is "the router
        was reached", not the router's answer.
        """

        duplicate = False

        def __getattr__(self, _name):
            return None

    async def spy(*args, **kwargs):
        reached.append("called")
        return Nothing()

    monkeypatch.setattr(webhooks, "handle_message", spy)
    return reached


@pytest.mark.parametrize(
    "text",
    [
        "Hi! I'd like to order — TBLJ3N8Q",  # a code no table holds
        "Hi! I'd like to order — TBL0OIL1",  # excluded characters
        "two chicken biryanis",  # not a scan at all
    ],
)
async def test_a_message_that_is_not_our_table_seats_nobody(
    chat, db, restaurant, menu, table, text, router_reached
):
    await scan(text)

    assert (
        await db.execute(select(TableSittingMember))
    ).scalars().all() == [], text
    # ⚠️ AND IT CONTINUED DOWN THE LADDER. Seating nobody is only half of
    # "falls through"; a rung that swallowed the message would pass the line
    # above and leave the diner with silence.
    assert router_reached, text


async def test_a_table_out_of_service_seats_nobody(
    chat, db, restaurant, menu, table, router_reached
):
    """Deactivating is how an owner takes a table out of use without destroying
    the orders that reference it — so its sticker must stop working while the
    code stays valid to look at."""
    table.active = False
    await db.commit()

    await scan(f"Hi! I'd like to order — {CODE}")

    assert (await db.execute(select(TableSittingMember))).scalars().all() == []
    assert router_reached


async def test_a_restaurant_with_dine_in_off_seats_nobody(
    chat, db, restaurant, menu, table, router_reached
):
    """⚠️ THE CAPABILITY IS CHECKED BEFORE THE CODE IS EVEN LOOKED UP. A
    restaurant that has not turned dine-in on has no business seating anybody,
    even at a table row that exists."""
    restaurant.dine_in_enabled = False
    await db.commit()

    await scan(f"Hi! I'd like to order — {CODE}")

    assert (await db.execute(select(TableSittingMember))).scalars().all() == []
    assert router_reached


async def test_a_scan_is_not_read_as_an_order_code(chat, db, restaurant, menu, table):
    """⚠️ **THE COLLISION §189 GUARDED, NOW PROVEN THROUGH THE REAL LADDER.**
    `_send_tracking` scans every message for `ND…` and runs on the same text.
    A table code it could match would be answered with "no such order" — so
    this asserts the scan reached dine-in rather than the tracker."""
    await scan(f"Hi! I'd like to order — {CODE}")

    assert (
        await db.execute(select(TableSittingMember))
    ).scalars().one() is not None
    assert not any(
        "order" in str(p).lower() and "couldn't find" in str(p).lower()
        for p in chat.recorder.sent
    )
