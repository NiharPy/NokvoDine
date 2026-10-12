"""A diner's money: taken once, split once, given back on every exit.

⚠️ THE PROPERTY THIS FILE EXISTS FOR IS THAT A REJECTED ORDER IS REFUNDED NO
MATTER HOW IT WAS REJECTED. There are three ways an order ends — the restaurant
refuses it, nobody answers and the sweeper cancels it, or the diner changes
their mind — and two of them go through `set_status` while the third
deliberately does not. A refund wired to one path passes a happy-path test and
loses somebody's money on the other two.
"""

from __future__ import annotations

import itertools
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.models.order import CancelledBy, Order, OrderItem, OrderStatus
from app.orders import payments
from app.orders.service import OrderService
from app.billing import cashfree


# ⚠️ SPLIT IS OPTED INTO HERE BECAUSE IT IS NO LONGER THE DEFAULT. Production
# has had `diner_payments_split_enabled` false throughout; the CODE defaulted to
# true, so these tests were exercising the split path by accident rather than by
# choice. Now the default is off — registering a Cashfree vendor sends money
# outward and must never be what happens when nobody chose — and every test that
# wants the split says so.
@pytest.fixture(autouse=True)
def _split_on(monkeypatch):
    from app.core.config import settings

    monkeypatch.setattr(settings, "diner_payments_split_enabled", True)

pytestmark = pytest.mark.asyncio


_seq = itertools.count(1)


async def make_order(db, restaurant, *, status=OrderStatus.pending_payment, paid=False):
    # ⚠️ A COUNTER, NOT THE CLOCK. Two orders made in the same second collide on
    # `orders.code`, and the tests that need two are the interesting ones.
    n = next(_seq)
    order = Order(
        restaurant_id=restaurant.id, code=f"ND{n:06d}",
        diner_wa_id="919000000099", status=status,
        subtotal_paise=40000, tax_paise=2000, delivery_paise=3900,
        service_paise=750, total_paise=46650, is_demo=False,
    )
    order.items = [OrderItem(name="Chicken Biryani", price_paise=40000, qty=1)]
    if paid:
        order.payment_txnid = f"dk{n}-2609-abcd1234"
        order.gateway_payment_id = f"cf-pay-{n}"
        order.paid_at = datetime.now(UTC)
    db.add(order)
    await db.commit()
    await db.refresh(order)
    return order


class Gateway:
    """Records what would have gone to Cashfree."""

    def __init__(self):
        self.refunds, self.splits, self.orders = [], [], []

    def install(self, monkeypatch, *, vendor_ready=True):
        async def refund(order_id, refund_id, amount_paise, *, note=""):
            self.refunds.append((order_id, refund_id, amount_paise))
            return {"refund_status": "SUCCESS"}

        async def split_order(order_id, *, vendor_id, vendor_paise):
            self.splits.append((order_id, vendor_id, vendor_paise))
            return {}

        async def create_order(**kw):
            self.orders.append(kw)
            return {"payment_session_id": "sess_123"}

        async def ready(vendor_id):
            return vendor_ready

        monkeypatch.setattr(cashfree, "refund", refund)
        monkeypatch.setattr(cashfree, "split_order", split_order)
        monkeypatch.setattr(cashfree, "create_order", create_order)
        monkeypatch.setattr(cashfree, "vendor_ready", ready)
        return self


@pytest.fixture
def gateway(monkeypatch):
    return Gateway().install(monkeypatch)


# ------------------------------------------------------------- identity


def test_the_prefix_tells_three_products_apart():
    assert payments.is_order_txnid(payments.txnid_for(42))
    assert not payments.is_order_txnid("mk1-2609-aa")   # campaign
    assert not payments.is_order_txnid("nk1-2609-aa")   # subscription
    assert not payments.is_order_txnid(None)


def test_a_refund_id_is_derived_so_a_retry_is_the_same_refund(db, restaurant):
    """⚠️ THE ONLY THING STOPPING A DOUBLE PAYOUT."""
    order = Order(code="ND12345", restaurant_id=restaurant.id,
                  diner_wa_id="9", status=OrderStatus.new, subtotal_paise=1,
                  tax_paise=0, delivery_paise=0, total_paise=1)
    assert payments.refund_id_for(order) == payments.refund_id_for(order)
    assert payments.refund_id_for(order) == "rfND12345"


# --------------------------------------------------------------- the split


def test_the_kitchens_share_is_the_total_minus_nokvos_fee(db, restaurant):
    order = Order(code="ND1", restaurant_id=restaurant.id, diner_wa_id="9",
                  status=OrderStatus.new, subtotal_paise=40000, tax_paise=2000,
                  delivery_paise=3900, service_paise=750, total_paise=46650)
    # ⚠️ SUBTRACTION FROM THE TOTAL THE DINER PAID, not a re-addition of parts.
    assert payments.restaurant_share_paise(order) == 45900
    assert payments.restaurant_share_paise(order) + order.service_paise == 46650


# ------------------------------------------------------------- checkout


async def test_checkout_refuses_when_the_bank_account_is_still_being_verified(
    db, restaurant, monkeypatch
):
    """⚠️ COLLECTING FIRST AND FINDING OUT AT SETTLEMENT IS THE EXPENSIVE ORDER."""
    Gateway().install(monkeypatch, vendor_ready=False)
    restaurant.cashfree_vendor_id = "rest1"
    order = await make_order(db, restaurant)
    with pytest.raises(cashfree.CashfreeError) as raised:
        await payments.checkout(db, order, restaurant)
    assert "still being verified" in str(raised.value)


async def test_checkout_refuses_a_restaurant_with_no_settlement_account(
    db, restaurant, gateway
):
    restaurant.cashfree_vendor_id = None
    order = await make_order(db, restaurant)
    with pytest.raises(cashfree.CashfreeError):
        await payments.checkout(db, order, restaurant)


async def test_checkout_charges_the_total_the_diner_was_shown(
    db, restaurant, gateway
):
    restaurant.cashfree_vendor_id = "rest1"
    order = await make_order(db, restaurant)
    out = await payments.checkout(db, order, restaurant)
    assert out["amount_paise"] == order.total_paise == 46650
    assert gateway.orders[0]["amount_paise"] == 46650
    assert out["session_id"] == "sess_123"
    assert payments.is_order_txnid(out["txnid"])


# ----------------------------------------------------- paying, once


async def test_payment_sends_the_order_to_the_kitchen(db, restaurant, gateway):
    order = await make_order(db, restaurant)
    order.payment_txnid = payments.txnid_for(order.id)
    await db.commit()

    await payments.apply_payment(
        db, order.payment_txnid, {"status": "SUCCESS", "payment_id": "cf1"}
    )
    await db.refresh(order)
    assert order.status is OrderStatus.new
    assert order.paid_at is not None
    assert order.gateway_payment_id == "cf1"


async def test_a_redelivered_webhook_does_not_pay_twice(db, restaurant, gateway):
    order = await make_order(db, restaurant)
    order.payment_txnid = payments.txnid_for(order.id)
    await db.commit()
    fields = {"status": "SUCCESS", "payment_id": "cf1"}

    await payments.apply_payment(db, order.payment_txnid, fields)
    await db.refresh(order)
    first_paid_at = order.paid_at
    await payments.apply_payment(db, order.payment_txnid, fields)
    await db.refresh(order)

    assert order.paid_at == first_paid_at
    assert order.status is OrderStatus.new


async def test_a_failed_payment_leaves_the_order_payable(db, restaurant, gateway):
    """⚠️ A TIMED-OUT UPI APP IS NOT A CHANGE OF MIND."""
    order = await make_order(db, restaurant)
    order.payment_txnid = payments.txnid_for(order.id)
    await db.commit()

    await payments.apply_payment(db, order.payment_txnid, {"status": "FAILED"})
    await db.refresh(order)
    assert order.status is OrderStatus.pending_payment
    assert order.paid_at is None


async def test_an_unknown_txnid_is_ignored_not_raised(db, restaurant, gateway):
    assert await payments.apply_payment(db, "dk999-9999-ffff", {"status": "SUCCESS"}) is None


# ------------------------------------------ split on acceptance, not capture


async def test_paying_does_not_split(db, restaurant, gateway):
    """⚠️ THE WHOLE REFUND ARCHITECTURE DEPENDS ON THIS.

    Cashfree refunds before a split go straight back to the diner's instrument.
    Splitting at capture would make every rejection a clawback out of a
    restaurant's settlement.
    """
    order = await make_order(db, restaurant)
    order.payment_txnid = payments.txnid_for(order.id)
    await db.commit()
    await payments.apply_payment(
        db, order.payment_txnid, {"status": "SUCCESS", "payment_id": "cf1"}
    )
    assert gateway.splits == []


async def test_accepting_splits_the_kitchens_share(db, restaurant, gateway):
    restaurant.cashfree_vendor_id = "rest1"
    await db.commit()
    order = await make_order(db, restaurant, status=OrderStatus.new, paid=True)

    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )
    await db.refresh(order)

    assert gateway.splits == [(order.payment_txnid, "rest1", 45900)]
    assert order.split_at is not None


async def test_a_kitchen_that_skips_straight_to_completed_is_still_paid(
    db, restaurant, gateway
):
    """⚠️ FORWARD SKIPS ARE LEGAL, so keying the split on `preparing` alone
    would never settle a one-tap kitchen."""
    restaurant.cashfree_vendor_id = "rest1"
    await db.commit()
    order = await make_order(db, restaurant, status=OrderStatus.new, paid=True)

    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.completed
    )
    assert len(gateway.splits) == 1


# ------------------------------------------------ refunds, on every path


async def test_a_rejected_order_is_refunded(db, restaurant, gateway):
    order = await make_order(db, restaurant, status=OrderStatus.new, paid=True)
    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.cancelled
    )
    await db.refresh(order)
    assert gateway.refunds == [(order.payment_txnid, f"rf{order.code}", 46650)]
    assert order.refunded_at is not None


async def test_a_diner_cancellation_is_refunded(db, restaurant, gateway):
    order = await make_order(db, restaurant, status=OrderStatus.new, paid=True)
    await OrderService(db).cancel(
        restaurant.id, order.code, by=CancelledBy.diner
    )
    assert len(gateway.refunds) == 1


async def test_the_sla_sweeper_refunds_what_it_auto_cancels(
    db, sessions, restaurant, gateway
):
    """⚠️ THE PATH THAT BYPASSES `set_status`, AND THEREFORE THE ONE A REFUND
    WIRED ONLY THERE WOULD SILENTLY MISS."""
    from app.orders.sla import SLASweeper

    order = await make_order(db, restaurant, status=OrderStatus.new, paid=True)
    order.created_at = datetime.now(UTC) - timedelta(hours=3)
    order.paid_at = order.created_at
    order.accepted_at = None
    await db.commit()

    result = await SLASweeper(sessions).sweep_once()

    assert result["cancelled"] == 1
    assert len(gateway.refunds) == 1, "an auto-cancelled order was not refunded"
    await db.refresh(order)
    assert order.status is OrderStatus.cancelled
    assert order.refunded_at is not None


async def test_an_unpaid_order_is_not_refunded(db, restaurant, gateway):
    """Nothing was taken, so there is nothing to give back."""
    order = await make_order(db, restaurant, status=OrderStatus.new, paid=False)
    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.cancelled
    )
    assert gateway.refunds == []


async def test_a_refund_is_not_issued_twice(db, restaurant, gateway):
    order = await make_order(db, restaurant, status=OrderStatus.new, paid=True)
    await payments.refund_for(db, order)
    await payments.refund_for(db, order)
    assert len(gateway.refunds) == 1


async def test_a_failed_refund_is_recorded_not_lost(db, restaurant, monkeypatch):
    """⚠️ MONEY OWED TO A PERSON MUST NOT DECAY INTO A LOG LINE."""
    async def refund(*a, **kw):
        raise cashfree.CashfreeError("gateway unavailable")
    monkeypatch.setattr(cashfree, "refund", refund)

    order = await make_order(db, restaurant, status=OrderStatus.new, paid=True)
    await payments.refund_for(db, order)
    await db.refresh(order)

    assert order.refunded_at is None
    assert "gateway unavailable" in (order.refund_error or "")


# ------------------------------------------------- the gate, and what it guards


def test_diner_payments_are_off_until_two_things_agree(monkeypatch, restaurant):
    """⚠️ A RESTAURANT MISSING EITHER OF THEM WOULD STOP RECEIVING ORDERS.

    With payments on, `place_order` produces something no kitchen can see. A
    restaurant with no settlement account would park every order in
    `pending_payment` forever, and the first symptom would be a quiet day —
    not an error. So the switch and a vendor id must agree.

    ⚠️ **THREE THINGS UNTIL §227, AND THE THIRD WAS A TENANT COHORT.**
    `ordering_pilot_restaurant_ids` was the list that decided which restaurants
    were allowed this; every restaurant gets every feature now, so the deployment
    switch is the whole of that question. The cohort is not a safety net worth
    keeping: it held `[1]` while the only tenant was 15, so it had silently been
    answering "nobody" for six features at once (README §223).
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "diner_payments_enabled", False)
    restaurant.cashfree_vendor_id = "rest1"
    assert payments.enabled(restaurant) is False

    monkeypatch.setattr(settings, "diner_payments_enabled", True)
    restaurant.cashfree_vendor_id = None
    assert payments.enabled(restaurant) is False

    restaurant.cashfree_vendor_id = "rest1"
    assert payments.enabled(restaurant) is True


def test_the_deployment_switch_is_the_only_thing_holding_payments_back(
    monkeypatch, restaurant
):
    """⚠️ **THE CORRECTION §227 HAD TO MAKE IN THE SAME BREATH.**

    Payments were off for the live tenant only because the cohort list excluded
    it — `diner_payments_enabled` was already true. So removing the cohort
    without flipping that switch would have turned payments ON for a trading
    restaurant, parking every new order in `pending_payment`, invisible to the
    kitchen. The switch was set false in Key Vault in the same change, and this
    pins that it is now load-bearing on its own.
    """
    from app.core.config import settings

    restaurant.cashfree_vendor_id = "rest1"
    monkeypatch.setattr(settings, "diner_payments_enabled", False)

    assert payments.enabled(restaurant) is False, (
        "with no cohort left, this switch is the only thing that can say no"
    )


async def test_an_unpaid_order_never_reaches_the_console(db, restaurant, gateway):
    """⚠️ THE SINGLE THING `pending_payment` EXISTS TO PREVENT."""
    from app.api.orders import list_orders

    unpaid = await make_order(db, restaurant, status=OrderStatus.pending_payment)
    paid = await make_order(db, restaurant, status=OrderStatus.new, paid=True)

    visible = await list_orders(db, restaurant.id)
    codes = {o.code for o in visible}

    assert paid.code in codes
    assert unpaid.code not in codes


# ------------------------------------------------------ what the diner is told


def test_a_paid_order_is_not_told_it_was_never_charged(db, restaurant):
    """⚠️ THE SENTENCE THAT BECAME A LIE. Telling somebody who just paid ₹466
    that they were not charged is how a refund becomes a chargeback."""
    from app.orders.notify import _cancellation_body

    order = Order(code="ND1", restaurant_id=restaurant.id, diner_wa_id="9",
                  status=OrderStatus.cancelled, cancelled_by=CancelledBy.restaurant,
                  subtotal_paise=40000, tax_paise=2000, delivery_paise=3900,
                  service_paise=750, total_paise=46650,
                  paid_at=datetime.now(UTC))

    said = _cancellation_body(order, "Paradise")
    assert "haven't been charged" not in said
    assert "466.50" in said
    assert "on its way back" in said


def test_an_unpaid_order_is_still_told_it_was_not_charged(db, restaurant):
    from app.orders.notify import _cancellation_body

    order = Order(code="ND1", restaurant_id=restaurant.id, diner_wa_id="9",
                  status=OrderStatus.cancelled, cancelled_by=CancelledBy.diner,
                  subtotal_paise=1, tax_paise=0, delivery_paise=0,
                  total_paise=1, paid_at=None)

    assert "haven't been charged" in _cancellation_body(order, "Paradise")


def test_the_refund_is_promised_in_the_future_tense(db, restaurant):
    """⚠️ WRITTEN BEFORE CASHFREE HAS BEEN CALLED. "has been refunded" would be
    a claim about something that has not happened and might fail."""
    from app.orders.notify import _cancellation_body

    order = Order(code="ND1", restaurant_id=restaurant.id, diner_wa_id="9",
                  status=OrderStatus.cancelled, cancelled_by=CancelledBy.system,
                  subtotal_paise=1, tax_paise=0, delivery_paise=0,
                  total_paise=46650, paid_at=datetime.now(UTC))

    said = _cancellation_body(order, "Paradise")
    assert "has been refunded" not in said
    assert "on its way back" in said


# ------------------------------------------------------- the diner's pay page


async def _get(db, path):
    import httpx
    from app.main import app
    from app.core.db import get_session

    app.dependency_overrides[get_session] = lambda: db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as c:
            return await c.get(path)
    finally:
        app.dependency_overrides.pop(get_session, None)


async def test_the_pay_page_opens_checkout_for_an_unpaid_order(
    db, restaurant, monkeypatch
):
    async def get_order(txnid):
        return {"payment_session_id": "session_abc"}
    monkeypatch.setattr(cashfree, "get_order", get_order)

    order = await make_order(db, restaurant)
    order.payment_txnid = "dk77-2609-aaaa1111"
    await db.commit()

    r = await _get(db, "/api/pay/dk77-2609-aaaa1111")
    assert r.status_code == 200
    assert "session_abc" in r.text
    assert order.code in r.text
    assert "466.50" in r.text


async def test_a_paid_order_is_not_offered_a_payment_button_again(
    db, restaurant, monkeypatch
):
    """⚠️ SHOWING CHECKOUT FOR A SETTLED ORDER TAKES MONEY TWICE."""
    async def get_order(txnid):
        raise AssertionError("must not reach the gateway for a settled order")
    monkeypatch.setattr(cashfree, "get_order", get_order)

    order = await make_order(db, restaurant, status=OrderStatus.new, paid=True)
    r = await _get(db, f"/api/pay/{order.payment_txnid}")

    assert r.status_code == 200
    assert "settled" in r.text
    assert "cashfree.js" not in r.text


async def test_an_unknown_link_says_so_without_leaking_anything(db, restaurant):
    r = await _get(db, "/api/pay/dk-nope-not-real")
    assert r.status_code == 200
    assert "couldn't find that order" in r.text


async def test_a_gateway_failure_says_nothing_has_been_charged(
    db, restaurant, monkeypatch
):
    async def get_order(txnid):
        raise cashfree.CashfreeError("gateway down")
    monkeypatch.setattr(cashfree, "get_order", get_order)

    order = await make_order(db, restaurant)
    order.payment_txnid = "dk78-2609-bbbb2222"
    await db.commit()

    r = await _get(db, "/api/pay/dk78-2609-bbbb2222")
    assert "Nothing has been charged" in r.text
    assert "cashfree.js" not in r.text


# --------------------------------------- refunds are asynchronous, and settle late


async def test_an_accepted_refund_is_not_a_settled_one(db, restaurant, monkeypatch):
    """⚠️ THE BUG THIS PREVENTS LOSES SOMEBODY'S MONEY SILENTLY.

    Cashfree refunds are asynchronous and this call commonly returns PENDING.
    Stamping `refunded_at` on acceptance meant a refund that was accepted and
    then FAILED read as settled forever: the order said the diner was paid
    back, their bank disagreed, and nothing reconciled the two.
    """
    async def refund(*a, **kw):
        return {"refund_status": "PENDING"}
    monkeypatch.setattr(cashfree, "refund", refund)

    order = await make_order(db, restaurant, status=OrderStatus.new, paid=True)
    await payments.refund_for(db, order)
    await db.refresh(order)

    assert order.refund_id == f"rf{order.code}"   # asked for
    assert order.refunded_at is None              # not yet given back


async def test_the_webhook_settles_a_pending_refund(db, restaurant, gateway):
    order = await make_order(db, restaurant, status=OrderStatus.new, paid=True)
    await payments.refund_for(db, order)
    await db.refresh(order)

    await payments.apply_refund(
        db, order.payment_txnid, {"kind": "refund", "status": "SUCCESS"}
    )
    await db.refresh(order)
    assert order.refunded_at is not None
    assert order.refund_error is None


async def test_a_failed_refund_reopens_the_debt(db, restaurant, monkeypatch):
    """⚠️ `refunded_at` IS CLEARED, SO SOMEBODY LOOKS AT THIS ORDER AGAIN."""
    async def refund(*a, **kw):
        return {"refund_status": "SUCCESS"}
    monkeypatch.setattr(cashfree, "refund", refund)

    order = await make_order(db, restaurant, status=OrderStatus.new, paid=True)
    await payments.refund_for(db, order)
    await db.refresh(order)
    assert order.refunded_at is not None

    await payments.apply_refund(
        db, order.payment_txnid,
        {"kind": "refund", "status": "REJECTED", "reason": "bank returned it"},
    )
    await db.refresh(order)
    assert order.refunded_at is None
    assert "rejected" in (order.refund_error or "")


def test_a_refund_webhook_is_not_read_as_a_payment():
    """⚠️ "SUCCESS" MEANS OPPOSITE THINGS IN THE TWO PAYLOADS.

    A successful refund routed as a payment would read as a successful payment
    on that order — and could send a cancelled order to the kitchen.
    """
    from app.api.billing import _verdict_from

    refund = _verdict_from({"type": "REFUND_STATUS_WEBHOOK", "data": {"refund": {
        "order_id": "dk42-2609-abcd", "refund_status": "SUCCESS",
        "cf_refund_id": "rf1", "refund_amount": 466.50,
    }}})
    assert refund["kind"] == "refund"
    assert refund["txnid"] == "dk42-2609-abcd"

    payment = _verdict_from({"type": "PAYMENT_SUCCESS_WEBHOOK", "data": {
        "order": {"order_id": "dk42-2609-abcd"},
        "payment": {"payment_status": "SUCCESS", "cf_payment_id": "p1"},
    }})
    assert payment["kind"] == "payment"


async def test_a_refund_verdict_never_sends_an_order_to_the_kitchen(
    db, restaurant, gateway
):
    """The whole point of `kind`, end to end through the router."""
    from app.billing.service import apply_response

    order = await make_order(db, restaurant)
    order.payment_txnid = payments.txnid_for(order.id)
    await db.commit()

    await apply_response(db, {
        "kind": "refund", "txnid": order.payment_txnid, "status": "SUCCESS",
    })
    await db.refresh(order)
    assert order.status is OrderStatus.pending_payment, "a refund paid an order"


# ------------------------------------------- one gate, not two, before paying


async def test_a_paying_diner_is_not_asked_to_confirm_first(
    db, restaurant, menu, monkeypatch, gateway
):
    """⚠️ THE FORM ENDS WITH "Pay ₹466.50" — THE NEXT MESSAGE MUST TAKE MONEY.

    Fast checkout puts a total in front of somebody before an order is
    committed. The payment page does the same thing and does it harder: a tap
    is reversible inattention, a payment is not. Running both gave the diner a
    total, a confirm button, another total and a pay button for one order, and
    read as the bot having forgotten what it just asked.
    """
    from app.chat.navigation import AddressNavigation
    from app.core.config import settings

    monkeypatch.setattr(settings, "ordering_fast_checkout", True)
    monkeypatch.setattr(settings, "diner_payments_enabled", True)
    restaurant.cashfree_vendor_id = "rest1"
    await db.commit()

    reviewed = []

    async def review(*args, **kwargs):
        reviewed.append(1)
        return []

    import app.chat.checkout as checkout_mod
    monkeypatch.setattr(checkout_mod, "review", review)

    placed = []

    async def place(self, restaurant_, diner, address, **kw):
        placed.append(1)
        return []

    from app.chat.navigation import CartNavigation
    monkeypatch.setattr(CartNavigation, "place", place)

    await AddressNavigation(db)._review_or_place(restaurant, "919000000099", None)

    assert placed == [1], "a paying diner should go straight to placement"
    assert reviewed == [], "the confirm step ran as well as the payment ask"


async def test_fast_checkout_still_confirms_when_nobody_is_paying(
    db, restaurant, monkeypatch
):
    """⚠️ THE UNPAID PATH MUST NOT MOVE. Fast checkout is the only total a
    diner sees there."""
    from app.chat.navigation import AddressNavigation, CartNavigation
    from app.core.config import settings

    monkeypatch.setattr(settings, "ordering_fast_checkout", True)
    monkeypatch.setattr(settings, "diner_payments_enabled", False)

    reviewed, placed = [], []

    async def review(*a, **kw):
        reviewed.append(1)
        return []

    async def place(self, *a, **kw):
        placed.append(1)
        return []

    import app.chat.checkout as checkout_mod
    monkeypatch.setattr(checkout_mod, "review", review)
    monkeypatch.setattr(CartNavigation, "place", place)

    await AddressNavigation(db)._review_or_place(restaurant, "919000000099", None)

    assert reviewed == [1]
    assert placed == []


# ----------------------------------------- the diner hears something after paying


async def test_paying_sends_a_confirmation(db, restaurant, gateway):
    """⚠️ THE MESSAGE PLACEMENT USED TO CARRY, AND BRIEFLY NOBODY DID.

    `_KINDS` has no entry for `new` because, before diner payments, placement
    already told the diner their order was with the kitchen. With payments on,
    placement sends a payment LINK instead — so a diner paid and heard nothing
    at all until the kitchen started cooking.
    """
    from sqlalchemy import select
    from app.models.notification import Notification, NotificationKind

    order = await make_order(db, restaurant)
    order.payment_txnid = payments.txnid_for(order.id)
    await db.commit()

    await payments.apply_payment(
        db, order.payment_txnid, {"status": "SUCCESS", "payment_id": "cf1"}
    )

    notes = (await db.execute(
        select(Notification).where(Notification.order_code == order.code)
    )).scalars().all()

    paid = [n for n in notes if n.kind is NotificationKind.order_paid]
    assert len(paid) == 1, "paying sent the diner nothing"
    # It is the only receipt they get — the payment page is gone by now.
    assert "466.50" in paid[0].body
    assert order.code in paid[0].body


async def test_an_unpaid_order_reaching_the_kitchen_is_not_told_it_paid(
    db, restaurant, gateway
):
    """⚠️ THE UNPAID PATH STILL HAS ITS PLACEMENT CONFIRMATION.

    An order born `new` must not get a second message claiming money arrived —
    none did.
    """
    from sqlalchemy import select
    from app.models.notification import Notification, NotificationKind
    from app.orders.service import OrderService

    order = await make_order(db, restaurant, status=OrderStatus.new, paid=False)
    await OrderService(db).set_status(
        restaurant.id, order.code, OrderStatus.preparing
    )

    notes = (await db.execute(
        select(Notification).where(Notification.order_code == order.code)
    )).scalars().all()
    assert not [n for n in notes if n.kind is NotificationKind.order_paid]


async def test_a_redelivered_payment_webhook_confirms_once(db, restaurant, gateway):
    """⚠️ CASHFREE REDELIVERS. Two receipts for one payment is alarming."""
    from sqlalchemy import select
    from app.models.notification import Notification, NotificationKind

    order = await make_order(db, restaurant)
    order.payment_txnid = payments.txnid_for(order.id)
    await db.commit()
    fields = {"status": "SUCCESS", "payment_id": "cf1"}

    await payments.apply_payment(db, order.payment_txnid, fields)
    await payments.apply_payment(db, order.payment_txnid, fields)

    notes = (await db.execute(
        select(Notification).where(Notification.order_code == order.code)
    )).scalars().all()
    assert len([n for n in notes if n.kind is NotificationKind.order_paid]) == 1
