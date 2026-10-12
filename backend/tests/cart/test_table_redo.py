"""Sending a table its menu Flow again, from the console (README §209).

Two things this must get right: it must not bring its own idea of Meta's
24-hour window, and it must not touch the cart. A "redo" that emptied the
table's order would throw away a round somebody is part-way through.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from app.cart.service import CartService
from app.core.config import settings
from app.dine_in import resend
from app.models.messaging import ProcessedMessage
from app.models.table import RestaurantTable, TableSitting, TableSittingMember

pytestmark = pytest.mark.asyncio

ALICE = "919000000001"
BOB = "919000000002"


@pytest.fixture(autouse=True)
def flow_on(monkeypatch):
    monkeypatch.setattr(settings, "ordering_table_flow_enabled", True)


class _Channel:
    """A channel that records what it was handed, so the assertions are about
    the payload rather than about a provider being reachable."""

    def __init__(self) -> None:
        self.sent: list[dict] = []

    async def send(self, payload: dict) -> str:
        self.sent.append(payload)
        return f"wamid.{len(self.sent)}"


@pytest.fixture
def channel(monkeypatch):
    sender = _Channel()

    async def _provider_for(db, restaurant_id):
        return sender

    from app.channels import registry

    monkeypatch.setattr(registry, "provider_for", _provider_for)
    return sender


async def _seated(db, restaurant, *diners, account=True):
    table = RestaurantTable(restaurant_id=restaurant.id, label="7", code="TBLK7M2P")
    db.add(table)
    await db.commit()
    await db.refresh(table)
    sitting = TableSitting(restaurant_id=restaurant.id, table_id=table.id)
    db.add(sitting)
    await db.commit()
    await db.refresh(sitting)
    for diner in diners:
        db.add(
            TableSittingMember(
                sitting_id=sitting.id,
                restaurant_id=restaurant.id,
                diner_wa_id=diner,
            )
        )
    if account:
        from app.models.whatsapp import ChannelProvider, WhatsAppAccount

        db.add(
            WhatsAppAccount(
                restaurant_id=restaurant.id,
                provider=ChannelProvider.meta_cloud,
                table_flow_id="table-flow",
                waba_id="w",
                phone_number_id="p",
                # ⚠️ **§231: AN ENDPOINT-BACKED FLOW NEEDS A REGISTERED KEY.**
                # Meta encrypts the exchange with whatever key the SENDING
                # NUMBER holds, so `offer` declines when there is none rather
                # than sending a form nobody can open.
                flow_key_uploaded_at=datetime(2026, 10, 1, tzinfo=UTC),
            )
        )
    await db.commit()
    return table, sitting


async def _spoke(db, diner, *, ago=timedelta(minutes=5)):
    """A recent inbound message, which is what opens the 24-hour window."""
    db.add(
        ProcessedMessage(
            provider_message_id=f"in.{diner}.{ago.total_seconds()}",
            diner_wa_id=diner,
            received_at=datetime.now(UTC) - ago,
        )
    )
    await db.commit()


async def test_every_phone_at_the_table_gets_the_form(
    db, restaurant, menu, channel
):
    """⚠️ A SITTING SHARES A CART, so a form sent to one member is a form the
    others cannot use — §205 made the same call about the bill."""
    table, _ = await _seated(db, restaurant, ALICE, BOB)
    await _spoke(db, ALICE)
    await _spoke(db, BOB)

    outcome = await resend.to_table(db, restaurant, table)

    assert outcome.sent == 2
    assert (outcome.outside_window, outcome.paused, outcome.failed) == (0, 0, 0)
    assert len(channel.sent) == 2
    # It is the dine-in form, not a text message.
    cta = channel.sent[0]["interactive"]["action"]["parameters"]["flow_cta"]
    assert cta == "See the menu"


async def test_a_diner_outside_the_window_is_never_attempted(
    db, restaurant, menu, channel
):
    """⚠️ **IT MUST NOT BRING ITS OWN IDEA OF THE WINDOW.** `gate.within_window`
    moved out of `Notifier` for this — a free-form send outside the window earns
    a rejection, and "repeated policy violations put the WhatsApp integration —
    the thing the whole product runs on — at risk"."""
    table, _ = await _seated(db, restaurant, ALICE, BOB)
    await _spoke(db, ALICE)
    await _spoke(db, BOB, ago=timedelta(days=2))

    outcome = await resend.to_table(db, restaurant, table)

    assert (outcome.sent, outcome.outside_window) == (1, 1)
    assert len(channel.sent) == 1, "the stale diner was never attempted"


async def test_a_paused_conversation_is_held(db, restaurant, menu, channel):
    """The owner is running this conversation by hand right now."""
    from app.messaging import gate

    table, _ = await _seated(db, restaurant, ALICE)
    await _spoke(db, ALICE)
    await gate.pause(db, restaurant.id, ALICE)
    # `gate.pause` sets the field and leaves the commit to its caller — the
    # console's pause route owns the transaction. Committing here is what makes
    # this the state the resend would actually meet.
    await db.commit()

    outcome = await resend.to_table(db, restaurant, table)

    assert (outcome.sent, outcome.paused) == (0, 1)
    assert channel.sent == []


async def test_it_does_not_touch_the_cart(db, restaurant, menu, channel):
    """⚠️ A "REDO" THAT EMPTIED THE ORDER would throw away a round somebody is
    part-way through, which is not what the word means to whoever pressed it."""
    table, _ = await _seated(db, restaurant, ALICE)
    await _spoke(db, ALICE)
    await CartService(db).add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 2)

    await resend.to_table(db, restaurant, table)

    cart = await CartService(db).get_cart(restaurant.id, ALICE)
    assert cart is not None
    assert [(item.menu_item_id, item.quantity) for item in cart.items] == [
        (menu["chicken_biryani"].id, 2)
    ]


async def test_a_table_nobody_is_sitting_at_is_refused(db, restaurant, menu, channel):
    table = RestaurantTable(restaurant_id=restaurant.id, label="8", code="TBLQ8N3R")
    db.add(table)
    await db.commit()
    await db.refresh(table)

    with pytest.raises(resend.NobodySeated):
        await resend.to_table(db, restaurant, table)


async def test_a_sitting_with_no_phone_is_refused(db, restaurant, menu, channel):
    """Saying so beats reporting a successful send of nothing."""
    table, _ = await _seated(db, restaurant)

    with pytest.raises(resend.NobodySeated):
        await resend.to_table(db, restaurant, table)


async def test_the_window_predicate_is_the_notifiers_own(db, restaurant):
    """⚠️ TWO COPIES OF A 23h45m WINDOW IS HOW ONE OF THEM BECOMES 24. The
    resend and the queue have to ask the same question of the same data."""
    from app.messaging import gate
    from app.messaging.notifier import Notifier

    await _spoke(db, ALICE)

    assert await gate.within_window(db, ALICE) is True
    # The notifier's method is now a delegation, asserted so a future edit that
    # re-inlines it fails here rather than drifting silently.
    assert await Notifier(lambda: None)._within_window(db, ALICE) is True
    assert await gate.within_window(db, "910000000000") is False
