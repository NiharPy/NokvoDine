"""Turning an order transition into the message a diner actually receives.

Templated, never model-generated. `ReplyComposer` writes answers with a model
because a question deserves a real reply; this writes receipts, and §24 settled
that distinction — a model rephrasing "your order is cancelled" can tell someone
something that did not happen, and there is no upside to trade against that.

Rendering happens when the row is WRITTEN, not when it is sent. The queued row
therefore shows exactly what will reach the phone, which makes the notification
log readable evidence rather than a set of instructions to be re-interpreted
later.

Returns `None` for transitions that are not worth a message. `new` needs none —
the diner has just been shown their confirmation — and messaging on every
internal change would train people to ignore the channel.
"""

from __future__ import annotations

from app.core.money import rupees
from app.models.notification import Notification, NotificationKind
from app.models.order import (
    NO_RESPONSE_WORDING,
    FulfilmentMode,
    REJECTION_WORDING,
    CancelledBy,
    Order,
    OrderStatus,
    RejectionReason,
)

# Which transitions earn a message, and what kind.
# ⚠️ THREE OF THESE WERE REMOVED WHEN THE TRACKER BECAME LIVE, AND THE TWO
# THAT STAYED ARE NOT AN OVERSIGHT.
#
# `ready` and `out_for_delivery` used to arrive as their own messages because
# the tracker was baked at send time and could not show them. It is now a
# data-exchange flow (README §60) that reads the order on every open, so those
# two said nothing the diner could not already see — notification for its own
# sake, three pings for one meal.
#
# `completed` still fires, but it no longer announces the delivery: the tracker
# says that. It is the one moment a diner is finished with this restaurant and
# open to another, so it carries the discovery hand-off instead.
#
# ⚠️ `cancelled` AND `order_slow` STAY, AND MUST. A flow is PULL — it says
# what is true when somebody opens it, and somebody whose order is not coming
# has no reason to open anything. Both of these are the product reaching out to
# say something the diner cannot otherwise learn: that their food is not coming
# and they have not been charged, and that an order is running late before it is
# auto-cancelled. §28 calls the second mandatory for exactly this reason.
_KINDS: dict[OrderStatus, NotificationKind] = {
    OrderStatus.preparing: NotificationKind.order_preparing,
    OrderStatus.completed: NotificationKind.order_completed,
    OrderStatus.cancelled: NotificationKind.order_cancelled,
}


# Shared with the WhatsApp composer and discovery — see app/core/money.py.
_rupees = rupees


def _discovery_link() -> str:
    """Where to find the central bot.

    A `wa.me` link to NOKVO's own number when one is configured, and the web
    surface otherwise. Never a bare "search for us" — an instruction a diner
    has to act on from memory is one nobody acts on.
    """
    from app.core.config import settings

    if settings.platform_display_number:
        return f"https://wa.me/{settings.platform_display_number}"
    base = (settings.public_base_url or "").rstrip("/")
    return f"{base}/dine" if base else "nokvo.com/dine"


def _cancellation_body(order: Order, restaurant_name: str) -> str:
    """Why it was cancelled, in words, and what to do next.

    "Your order was cancelled" alone is the message that generates a phone call.
    The three cases read very differently to the person receiving them, so they
    are written separately rather than parameterised into one sentence.

    ⚠️ **"YOU HAVEN'T BEEN CHARGED" BECAME A LIE THE DAY DINERS PAID UP FRONT.**
    Every branch below said it, and it was true for as long as money never
    moved. Now it is true only for an order that was never paid — so the
    sentence is chosen from `order.paid_at` rather than asserted. Telling
    somebody who has just paid ₹466 that they were not charged is how a refund
    turns into a chargeback.
    """
    money = _money_sentence(order)

    # The sweeper's own sentence, imported rather than retyped — this was a
    # second copy of the literal `app/orders/sla.py` writes.
    from app.orders.sla import SWEPT_UNPAID

    if order.cancellation_reason == SWEPT_UNPAID:
        return (
            f"The payment window for order {order.code} has closed, so it is "
            "cancelled. The kitchen has not started it. If a payment reaches "
            "us after cancellation, we will refund it to the original payment "
            "method. Message me to start a fresh order."
        )

    if order.cancelled_by is CancelledBy.diner:
        # ⚠️ "NOTHING WILL BE DELIVERED" IS THE WRONG SENTENCE FOR A COLLECTION,
        # and it is the kind of wrong that reads as a system talking past you:
        # somebody who was going to drive over is told about a delivery that was
        # never going to happen. One clause, chosen from the mode.
        nothing = (
            "There is nothing to collect"
            if order.fulfilment_mode is FulfilmentMode.takeaway
            else "Nothing will be delivered"
        )
        return f"Order {order.code} is cancelled as you asked. {nothing}{money}"

    if order.cancelled_by is CancelledBy.system:
        return (
            f"Sorry — we've had to cancel order {order.code} because "
            f"{NO_RESPONSE_WORDING}.{money} Send a message "
            f"and I'll put it through again, or try something else."
        )

    # The restaurant rejected it. The reason is the whole value of the message.
    reason = order.cancellation_reason or ""
    try:
        wording = REJECTION_WORDING[RejectionReason(reason)]
    except ValueError:
        wording = REJECTION_WORDING[RejectionReason.other]
    return (
        f"Sorry — {restaurant_name} can't take order {order.code}: {wording}."
        f"{money} Tell me what you'd like instead and I'll sort it out."
    )


def _governed_by_v3(order: Order) -> bool:
    """Whether the retained-fee terms apply to this order.

    Imported lazily for the same reason `_money_sentence` does it: `payments`
    reaches back into this module for cancellation wording, and a module-level
    import would close the circle.
    """
    from app.orders.payments import governed_by_v3

    return governed_by_v3(order)


def _refundable_if_cancelled(order: Order) -> int:
    """What this diner would get back if they cancelled now, in paise.

    Lazily imported for `_governed_by_v3`'s reason exactly — `payments` imports
    this module for its cancellation wording, so the edge has to go one way at
    module level.

    ⚠️ **A SHIM AND NOT A COPY OF THE RULE.** `payments` owns the arithmetic;
    this exists so `payment_received` can promise the figure the refund will
    actually pay rather than subtract its own.
    """
    from app.orders.payments import refundable_if_diner_cancels

    return refundable_if_diner_cancels(order)


def _money_sentence(order: Order) -> str:
    """What happened to the diner's money, if any of it moved.

    ⚠️ THE REFUND IS PROMISED, NOT REPORTED, AND THE TENSE IS DELIBERATE. This
    message is written in the same transaction as the cancellation, BEFORE
    `payments.refund_for` has called Cashfree — so "has been refunded" would be
    a claim about something that has not happened yet and might fail. "on its
    way back" is true the moment the cancellation is, and stays true.

    The bank timing is named because it is the question that follows, and
    because it is the bank's, not ours.

    ⚠️ **A RETAINED FEE IS STATED, NOT QUIETLY SUBTRACTED.** A diner told their
    money is "on its way back" who then receives less than they paid reads it
    as a short refund and opens a dispute. The kept amount and the reason are
    named here, in the message that breaks the news, rather than left for them
    to work out from a bank statement days later.
    """
    if order.paid_at is None:
        return " and you haven't been charged."

    from app.orders.payments import refundable_paise

    # The stored figure when there is one, because that is what was actually
    # asked for. Otherwise the same function that is about to ask — this
    # sentence is written in the cancelling transaction and `refund_for` runs
    # after the commit, so the column is usually still NULL here. One function
    # either way, so the sentence and the request cannot disagree.
    amount = (
        int(order.refund_amount_paise)
        if order.refund_amount_paise is not None
        else refundable_paise(order)
    )
    kept = int(order.total_paise or 0) - amount
    if kept > 0:
        return (
            f" {rupees(amount)} of your {rupees(order.total_paise)} is on its "
            f"way back to the way you paid — the {rupees(kept)} platform fee is "
            f"not returned when you cancel. Most banks take 5-7 working days."
        )
    return (
        f" Your payment of {rupees(order.total_paise)} is on its way back to "
        f"the way you paid — most banks take 5-7 working days."
    )


def for_status_change(
    order: Order, restaurant_name: str, prep_time_minutes: int
) -> Notification | None:
    """The message for this order's CURRENT status, or None if it needs none."""
    # ⚠️ **`ready` EARNS A MESSAGE FOR A COLLECTION AND NOT FOR A DELIVERY, AND
    # THAT IS THIS MODULE'S OWN TEST APPLIED, NOT AN EXCEPTION TO IT.** The
    # note above `_KINDS` says a status is worth a message only when the diner
    # "cannot otherwise learn" it, because the tracker is a live flow they can
    # open. That argument retired `ready` for deliveries: a rider is coming
    # either way and nothing is asked of the diner.
    #
    # For a collection `ready` is the one moment the diner must ACT — get up,
    # get in the car, go. A flow is PULL, and somebody who does not know their
    # food is waiting has no reason to open anything. Same test, opposite
    # answer, for the same reason `order_undeliverable` was added.
    #
    # ⚠️ AND `NotificationKind.order_ready` ALREADY EXISTED, emitted by nothing
    # since the tracker took over. It is reused rather than replaced: the kind
    # is right, it simply had no case left until collections existed.
    if (
        order.fulfilment_mode is FulfilmentMode.takeaway
        and order.status is OrderStatus.ready
    ):
        return Notification(
            event_key=Notification.key_for(
                order.code, NotificationKind.order_ready
            ),
            diner_wa_id=order.diner_wa_id,
            restaurant_id=order.restaurant_id,
            order_code=order.code,
            kind=NotificationKind.order_ready,
            body=(
                f"🍽️ Order *{order.code}* is ready to collect at "
                f"{restaurant_name}. See you shortly!"
            ),
        )

    kind = _KINDS.get(order.status)
    if kind is None:
        return None

    if order.status is OrderStatus.preparing:
        body = (
            f"👨‍🍳 {restaurant_name} is cooking order {order.code} now — about "
            f"{prep_time_minutes} minutes."
        )
    elif order.status is OrderStatus.completed:
        # ⚠️ NOT "YOUR ORDER ARRIVED". They know — they are holding it, and
        # the tracker says so if they look. This is the one moment a diner is
        # done with this restaurant and receptive to another, so the last
        # message of an order is the only one that points anywhere else.
        #
        # The RESTAURANT'S OWN BOT sends it, which is the only reason it is
        # allowed to: NOKVO advertising inside a tenant's thread would be
        # spending their customer relationship. It reads as a recommendation
        # from the kitchen, because it is one.
        body = (
            f"✅ Order {order.code} — {_rupees(order.total_paise)}. Enjoy!\n\n"
            f"Message me any time to order again. And if you fancy something "
            f"different next time, *NOKVO Dine* finds kitchens near you: "
            f"{_discovery_link()}"
        )
    else:
        body = _cancellation_body(order, restaurant_name)

    return Notification(
        event_key=Notification.key_for(order.code, kind),
        diner_wa_id=order.diner_wa_id,
        restaurant_id=order.restaurant_id,
        order_code=order.code,
        kind=kind,
        body=body,
    )


def payment_received(
    order: Order, restaurant_name: str, prep_time_minutes: int
) -> Notification:
    """The diner paid. Tell them the order is actually with the kitchen now.

    ⚠️ **NOT IN `_KINDS`, BECAUSE IT IS A TRANSITION AND NOT A STATUS.** Every
    other message here is keyed on where the order IS; this one is about how it
    got there. An order born `new` on the unpaid path already had its
    confirmation at placement and must not get a second one — only
    `pending_payment -> new` earns this, which is why `OrderService.set_status`
    decides it rather than `for_status_change`.

    ⚠️ AND IT NAMES THE AMOUNT. It is the only receipt the diner gets for money
    that has actually left their account; the payment page they came from is
    gone by the time they read this.
    """
    return Notification(
        event_key=Notification.key_for(order.code, NotificationKind.order_paid),
        diner_wa_id=order.diner_wa_id,
        restaurant_id=order.restaurant_id,
        order_code=order.code,
        kind=NotificationKind.order_paid,
        body=(
            f"✅ Payment received — {_rupees(order.total_paise)}.\n\n"
            f"Order *{order.code}* is with {restaurant_name} now. I'll let you "
            f"know as soon as they start cooking — usually about "
            f"{prep_time_minutes} minutes once they do.\n\n"
            # ⚠️ THE WINDOW AND ITS COST ARE STATED BEFORE THE BUTTON IS
            # PRESSED, not after. A diner who taps Cancel and only then learns
            # the fee is kept has been charged for a surprise; one who reads it
            # here has made a choice. The window is named in the kitchen's
            # terms ("until they start cooking") rather than the schema's
            # ("while the order is `new`"), because that is what they can see.
            #
            # ⚠️ AND THE COST IS ONLY MENTIONED WHEN IT IS TRUE. Under the v2
            # terms the charge came back on any pre-acceptance cancellation, so
            # for an order placed before v3 takes effect this sentence would be
            # a claim our own published document contradicts.
            # ⚠️ AND `diner_fee_paise` IS WHAT DECIDES, NOT `service_paise`.
            # On a kitchen that bears the fee this diner was charged nothing
            # for it, so there is nothing for them to forfeit and the
            # full-refund sentence is the true one — which is also exactly what
            # `payments.refundable_paise` pays out. Both read the same property
            # so the promise and the arithmetic cannot drift.
            #
            # ⚠️ **AND IT NAMES WHAT COMES BACK, NOT ONLY WHAT IS KEPT.** This
            # said just "the ₹7.50 platform fee isn't refunded", which is the
            # half of the rule that costs the diner something. Somebody reading
            # only that cannot tell whether the rest is refunded, partially
            # refunded, or at the kitchen's discretion — and the customer terms
            # promise the whole of it back minus that fee. Both halves, in the
            # order a worried person reads them: what returns, then what does
            # not.
            #
            # ⚠️ **THE FIGURE COMES FROM `refundable_if_diner_cancels`, NEVER
            # FROM A SUBTRACTION HERE.** `total − diner_fee_paise` written at
            # this call site is a second expression of the refund rule, and the
            # day one of them changes this message promises an amount Cashfree
            # does not send. Same reasoning `_cancellation_body` gives for
            # calling `refundable_paise` rather than doing its own arithmetic.
            + (
                f"_You can cancel until they start cooking — everything except "
                f"the {_rupees(order.diner_fee_paise)} platform fee comes back, "
                f"which is {_rupees(_refundable_if_cancelled(order))}._"
                if _governed_by_v3(order) and order.diner_fee_paise
                else "_You can cancel until they start cooking, and you'll be "
                "refunded in full._"
            )
        ),
    )


def undeliverable_warning(order: Order, restaurant_name: str) -> Notification:
    """Cooked, and no courier will carry it.

    ⚠️ **THE ONE THING A TRACKER CANNOT SHOW.** It reads the ORDER, and
    `dispatcher._give_up` leaves the order at `preparing` on purpose — so a
    diner who opens the tracker sees "being cooked now" for as long as the
    problem lasts, and a diner who does not open it learns nothing at all. That
    is the same test `order_slow` and `cancelled` pass and `out_for_delivery`
    failed: does the product need to reach out, or is somebody merely not
    looking at something that already says it.

    ⚠️ IT MAKES NO CLAIM ABOUT MONEY. `slow_order_warning` can say "you haven't
    been charged" because nothing was; with diner payments on, this order IS
    paid for, and a reassurance that is false is worse than none. Nothing is
    promised except that a person will follow up, which is exactly what
    `_give_up` arranges by leaving the decision to one.

    ⚠️ AND IT DOES NOT SAY THE ORDER IS CANCELLED, because it is not. Saying so
    would be the system announcing a decision it has explicitly refused to make.
    """
    return Notification(
        event_key=Notification.key_for(
            order.code, NotificationKind.order_undeliverable
        ),
        diner_wa_id=order.diner_wa_id,
        restaurant_id=order.restaurant_id,
        order_code=order.code,
        kind=NotificationKind.order_undeliverable,
        body=(
            f"Order *{order.code}* is ready at {restaurant_name}, but I'm "
            f"having trouble finding a rider for it. We're still trying — I'll "
            f"let you know the moment someone is on the way, and if we can't, "
            f"someone will be in touch to sort it out."
        ),
    )


def slow_order_warning(order: Order, restaurant_name: str) -> Notification:
    """Sent at SLA half-time, before any auto-cancel can happen.

    Mandatory rather than optional. Auto-cancel was chosen over escalation, so
    the one thing that must not happen is an order vanishing on a timer with no
    prior word — this is what makes the later cancellation comprehensible
    instead of alarming.
    """
    return Notification(
        event_key=Notification.key_for(order.code, NotificationKind.order_slow),
        diner_wa_id=order.diner_wa_id,
        restaurant_id=order.restaurant_id,
        order_code=order.code,
        kind=NotificationKind.order_slow,
        body=(
            f"Still waiting on {restaurant_name} to confirm order {order.code} "
            f"— sorry about the delay. I'll let you know the moment they do."
        ),
    )
