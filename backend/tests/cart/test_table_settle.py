"""Settling a table's whole visit in one payment (README §205).

The two things this must never do: bill a table for food it did not eat, and
take a payment that leaves some of its rounds still reading as owed.
"""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from app.cart.service import CartService
from app.core.config import settings
from app.dine_in import settle, sittings
from app.models.notification import NotificationKind
from app.models.order import OrderStatus
from app.models.table import RestaurantTable, TableSitting, TableSittingMember
from app.orders.service import OrderService

pytestmark = pytest.mark.asyncio

ALICE = "919000000001"
BOB = "919000000002"


@pytest.fixture(autouse=True)
def tab_on(monkeypatch):
    """⚠️ **IT NO LONGER TURNS THE TAB ON, BECAUSE THE TAB IS ON BY DEFAULT.**
    §230 moved `dine_in_running_tab` from a deployment switch to a restaurant
    column that defaults true, so this fixture has nothing to set — there is no
    `restaurant` in scope here anyway. What it still does is the half that
    matters to these tests: make `payments.enabled` say yes, so a bill can be
    raised at all."""
    from app.orders import payments as pay

    monkeypatch.setattr(pay, "enabled", lambda restaurant: True)


@pytest.fixture(autouse=True)
def no_gateway(monkeypatch):
    """Cashfree is not called in these tests, and that is the point of one seam.

    `_open_checkout` is the only network call in the settle path; stubbing it
    keeps every assertion below about OUR state machine rather than about a
    sandbox being reachable.
    """
    async def _fake(db, sitting, restaurant, bill):
        return f"https://example.test/api/pay/{bill.txnid}"

    monkeypatch.setattr(settle, "_open_checkout", _fake)


async def _seated(db, restaurant, *diners):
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
    await db.commit()
    return table, sitting


async def _round(db, restaurant, diner, item, quantity=1):
    await CartService(db).add_item(restaurant.id, diner, item.id, quantity)
    return await OrderService(db).place_order(restaurant.id, diner)


async def test_one_bill_covers_every_round(db, restaurant, menu):
    _, sitting = await _seated(db, restaurant, ALICE, BOB)
    first = await _round(db, restaurant, ALICE, menu["chicken_biryani"])
    second = await _round(db, restaurant, BOB, menu["butter_naan"], 2)

    bill = await settle.settle(db, sitting, restaurant, by_user_id=1)

    assert bill.total_paise == first.total_paise + second.total_paise
    assert [r.code for r in bill.rounds] == [first.code, second.code]
    assert bill.txnid.startswith("tk")
    # ⚠️ FROZEN ON THE SITTING, because a receipt has to keep saying what was
    # asked for even if a round is voided afterwards.
    await db.refresh(sitting)
    assert sitting.settled_paise == bill.total_paise
    assert sitting.settlement_txnid == bill.txnid
    assert sitting.settled_at is None, "billed is not paid"


async def test_every_phone_is_told_and_the_bill_comes_before_the_link(
    db, restaurant, menu
):
    """⚠️ §205's DECISION: EVERY MEMBER, FIRST TO PAY SETTLES.

    And two messages, in order. What a diner checks is not what they tap: a
    single message carrying both gets skimmed past the itemisation to the link,
    which is the half somebody disputes afterwards.
    """
    from sqlalchemy import select

    from app.models.notification import Notification

    _, sitting = await _seated(db, restaurant, ALICE, BOB)
    await _round(db, restaurant, ALICE, menu["chicken_biryani"])

    await settle.settle(db, sitting, restaurant, by_user_id=1)

    queued = list(
        (await db.execute(select(Notification).order_by(Notification.id)))
        .scalars()
        .all()
    )
    assert {n.diner_wa_id for n in queued} == {ALICE, BOB}
    for diner in (ALICE, BOB):
        theirs = [n for n in queued if n.diner_wa_id == diner]
        assert [n.kind for n in theirs] == [
            NotificationKind.table_bill,
            NotificationKind.table_payment_link,
        ]
        assert menu["chicken_biryani"].name in theirs[0].body
        assert "/api/pay/" in theirs[1].body


async def test_billing_twice_is_refused(db, restaurant, menu):
    """⚠️ TWO LIVE `tk…` IDS IS TWO PAYMENT LINKS IN A DINER'S CHAT, and the one
    that is not paid is indistinguishable from an unpaid table. `app/api/terms.py`
    refuses a second acceptance link on the same reasoning."""
    _, sitting = await _seated(db, restaurant, ALICE)
    await _round(db, restaurant, ALICE, menu["chicken_biryani"])
    first = await settle.settle(db, sitting, restaurant, by_user_id=1)

    with pytest.raises(settle.AlreadySettled) as refused:
        await settle.settle(db, sitting, restaurant, by_user_id=2)

    assert refused.value.txnid == first.txnid


async def test_a_table_that_owes_nothing_is_not_billed(db, restaurant, menu):
    _, sitting = await _seated(db, restaurant, ALICE)

    with pytest.raises(settle.NothingToSettle):
        await settle.settle(db, sitting, restaurant, by_user_id=1)


async def test_a_table_with_no_phone_is_not_billed(db, restaurant, menu):
    """Staff take cash. The tab stays owed and `close` keeps refusing, which is
    the honest state rather than a silent write-off."""
    _, sitting = await _seated(db, restaurant)  # no members
    await CartService(db).add_item(restaurant.id, ALICE, menu["butter_naan"].id, 1)

    with pytest.raises(settle.NothingToSettle):
        await settle.settle(db, sitting, restaurant, by_user_id=1)


async def test_the_capture_pays_every_round_and_the_sitting(db, restaurant, menu):
    """⚠️ **ONE CAPTURE, EVERY ROUND, ONE TRANSACTION.** A partial application is
    a table that still owes according to `tab()` and has paid according to the
    bank."""
    _, sitting = await _seated(db, restaurant, ALICE, BOB)
    first = await _round(db, restaurant, ALICE, menu["chicken_biryani"])
    second = await _round(db, restaurant, BOB, menu["butter_naan"], 2)
    bill = await settle.settle(db, sitting, restaurant, by_user_id=1)

    await settle.apply_payment(db, bill.txnid, {"status": "success"})

    for order in (first, second):
        await db.refresh(order)
        assert order.paid_at is not None
    await db.refresh(sitting)
    assert sitting.settled_at is not None
    owed, rounds = await sittings.tab(db, sitting.id)
    assert (owed, rounds) == (0, []), "and the table owes nothing afterwards"


async def test_a_settled_table_can_then_be_closed(db, restaurant, menu):
    """The ordering the system actually enforces: settle, then close."""
    _, sitting = await _seated(db, restaurant, ALICE)
    await _round(db, restaurant, ALICE, menu["chicken_biryani"])
    bill = await settle.settle(db, sitting, restaurant, by_user_id=1)

    with pytest.raises(sittings.Unsettled):
        await sittings.close(db, sitting, restaurant)

    await settle.apply_payment(db, bill.txnid, {"status": "success"})
    assert await sittings.close(db, sitting, restaurant) == 0
    await db.refresh(sitting)
    assert sitting.closed_at is not None


async def test_a_failed_payment_leaves_the_bill_standing(db, restaurant, menu):
    """⚠️ "A diner whose UPI app timed out has not changed their mind" —
    `payments.apply_payment`'s words about an order. The same link still works,
    which is why the txnid is stored once rather than rotated per attempt."""
    _, sitting = await _seated(db, restaurant, ALICE)
    served = await _round(db, restaurant, ALICE, menu["chicken_biryani"])
    bill = await settle.settle(db, sitting, restaurant, by_user_id=1)

    await settle.apply_payment(db, bill.txnid, {"status": "failure"})

    await db.refresh(sitting)
    await db.refresh(served)
    assert sitting.settled_at is None
    assert sitting.settlement_txnid == bill.txnid, "the same link still works"
    assert served.paid_at is None


async def test_a_redelivered_capture_settles_once(db, restaurant, menu):
    """Cashfree redelivers, and the browser return can arrive alongside it."""
    _, sitting = await _seated(db, restaurant, ALICE)
    await _round(db, restaurant, ALICE, menu["chicken_biryani"])
    bill = await settle.settle(db, sitting, restaurant, by_user_id=1)

    await settle.apply_payment(db, bill.txnid, {"status": "success"})
    await db.refresh(sitting)
    first_time = sitting.settled_at

    await settle.apply_payment(db, bill.txnid, {"status": "success"})
    await db.refresh(sitting)

    assert sitting.settled_at == first_time


async def test_a_forged_txnid_settles_nothing(db, restaurant, menu):
    """⚠️ THE REASON THE TXNID IS STORED RATHER THAN DECODED OUT OF ITSELF.
    `tk<id>-…` encodes the sitting, so a handler that parsed it would settle
    table 7 for nothing on a guessed string."""
    _, sitting = await _seated(db, restaurant, ALICE)
    served = await _round(db, restaurant, ALICE, menu["chicken_biryani"])

    await settle.apply_payment(
        db, f"tk{sitting.id}-2610-deadbeef", {"status": "success"}
    )

    await db.refresh(sitting)
    await db.refresh(served)
    assert sitting.settled_at is None
    assert served.paid_at is None


def test_the_prefix_is_told_apart_from_the_four_already_sharing_the_webhook():
    """⚠️ FIVE PRODUCTS, ONE ENDPOINT. The prefix is what stops an unknown id
    being unknown for five different reasons at once."""
    from app.billing.cancellation import is_cancellation_txnid
    from app.marketing.campaigns import is_campaign_txnid
    from app.orders.payments import is_order_txnid

    mine = settle.txnid_for(7)
    assert settle.is_settlement_txnid(mine)
    assert not is_order_txnid(mine)
    assert not is_campaign_txnid(mine)
    assert not is_cancellation_txnid(mine)
    # And the others are not mistaken for a table.
    from app.orders.payments import txnid_for as order_txnid

    assert not settle.is_settlement_txnid(order_txnid(3))


async def test_the_table_is_told_the_bill_is_settled(db, restaurant, menu):
    """⚠️ **EVERY PHONE, INCLUDING THE ONES THAT DID NOT PAY (§211).**

    §205 settled that any member may pay and the first one does — which leaves
    the others holding a payment link that will now refuse them. Without this
    they find that out by tapping it, which reads as a broken link rather than
    as a bill somebody else has already dealt with.
    """
    from sqlalchemy import select

    from app.models.notification import Notification, NotificationKind

    _, sitting = await _seated(db, restaurant, ALICE, BOB)
    await _round(db, restaurant, ALICE, menu["chicken_biryani"])
    bill = await settle.settle(db, sitting, restaurant, by_user_id=1)

    await settle.apply_payment(db, bill.txnid, {"status": "success"})

    told = list(
        (
            await db.execute(
                select(Notification).where(
                    Notification.kind == NotificationKind.table_bill_settled
                )
            )
        )
        .scalars()
        .all()
    )
    assert {n.diner_wa_id for n in told} == {ALICE, BOB}
    assert "settled" in told[0].body
    assert restaurant.name in told[0].body
    # ⚠️ IT CANNOT NAME WHO PAID, because `_open_checkout` keys the gateway
    # order on the SITTING rather than on one phone — deliberately, so a table
    # of four is not attributed to whoever scanned first.
    assert ALICE not in told[0].body and BOB not in told[0].body


async def test_a_failed_payment_thanks_nobody(db, restaurant, menu):
    """The receipt is written in the same transaction as the stamp, so there is
    no window where a table is thanked for money that did not arrive."""
    from sqlalchemy import select

    from app.models.notification import Notification, NotificationKind

    _, sitting = await _seated(db, restaurant, ALICE)
    await _round(db, restaurant, ALICE, menu["chicken_biryani"])
    bill = await settle.settle(db, sitting, restaurant, by_user_id=1)

    await settle.apply_payment(db, bill.txnid, {"status": "failure"})

    assert (
        await db.execute(
            select(Notification).where(
                Notification.kind == NotificationKind.table_bill_settled
            )
        )
    ).scalars().all() == []


async def test_a_redelivered_capture_thanks_them_once(db, restaurant, menu):
    """⚠️ "The insert failing IS the duplicate-suppression" — and a redelivered
    capture must not thank a table twice."""
    from sqlalchemy import func, select

    from app.models.notification import Notification, NotificationKind

    _, sitting = await _seated(db, restaurant, ALICE)
    await _round(db, restaurant, ALICE, menu["chicken_biryani"])
    bill = await settle.settle(db, sitting, restaurant, by_user_id=1)

    await settle.apply_payment(db, bill.txnid, {"status": "success"})
    await settle.apply_payment(db, bill.txnid, {"status": "success"})

    count = await db.scalar(
        select(func.count())
        .select_from(Notification)
        .where(Notification.kind == NotificationKind.table_bill_settled)
    )
    assert count == 1


async def test_the_receipt_names_what_was_billed(db, restaurant, menu):
    """⚠️ WHAT WAS ASKED FOR, NOT WHAT THE ROUNDS NOW SUM TO. A round voided
    between the bill and the capture must not change the figure in somebody's
    receipt — `settled_paise` is frozen for exactly that."""
    from sqlalchemy import select

    from app.core.money import rupees
    from app.models.notification import Notification, NotificationKind

    _, sitting = await _seated(db, restaurant, ALICE)
    placed = await _round(db, restaurant, ALICE, menu["chicken_biryani"])
    bill = await settle.settle(db, sitting, restaurant, by_user_id=1)

    await settle.apply_payment(db, bill.txnid, {"status": "success"})

    note = (
        await db.execute(
            select(Notification).where(
                Notification.kind == NotificationKind.table_bill_settled
            )
        )
    ).scalars().one()
    assert rupees(placed.total_paise) in note.body
