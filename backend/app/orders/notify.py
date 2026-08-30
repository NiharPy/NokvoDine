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
    REJECTION_WORDING,
    CancelledBy,
    Order,
    OrderStatus,
    RejectionReason,
)

# Which transitions earn a message, and what kind.
_KINDS: dict[OrderStatus, NotificationKind] = {
    OrderStatus.preparing: NotificationKind.order_preparing,
    OrderStatus.ready: NotificationKind.order_ready,
    OrderStatus.out_for_delivery: NotificationKind.order_out_for_delivery,
    OrderStatus.completed: NotificationKind.order_completed,
    OrderStatus.cancelled: NotificationKind.order_cancelled,
}


# Shared with the WhatsApp composer and discovery — see app/core/money.py.
_rupees = rupees


def _cancellation_body(order: Order, restaurant_name: str) -> str:
    """Why it was cancelled, in words, and what to do next.

    "Your order was cancelled" alone is the message that generates a phone call.
    The three cases read very differently to the person receiving them, so they
    are written separately rather than parameterised into one sentence.
    """
    if order.cancelled_by is CancelledBy.diner:
        return (
            f"Order {order.code} is cancelled as you asked. Nothing will be "
            f"delivered and you haven't been charged."
        )

    if order.cancelled_by is CancelledBy.system:
        return (
            f"Sorry — we've had to cancel order {order.code} because "
            f"{NO_RESPONSE_WORDING}. You haven't been charged. Send a message "
            f"and I'll put it through again, or try something else."
        )

    # The restaurant rejected it. The reason is the whole value of the message.
    reason = order.cancellation_reason or ""
    try:
        wording = REJECTION_WORDING[RejectionReason(reason)]
    except ValueError:
        wording = REJECTION_WORDING[RejectionReason.other]
    return (
        f"Sorry — {restaurant_name} can't take order {order.code}: {wording}. "
        f"You haven't been charged. Tell me what you'd like instead and I'll "
        f"sort it out."
    )


def for_status_change(
    order: Order, restaurant_name: str, prep_time_minutes: int
) -> Notification | None:
    """The message for this order's CURRENT status, or None if it needs none."""
    kind = _KINDS.get(order.status)
    if kind is None:
        return None

    if order.status is OrderStatus.preparing:
        body = (
            f"👨‍🍳 {restaurant_name} is cooking order {order.code} now — about "
            f"{prep_time_minutes} minutes."
        )
    elif order.status is OrderStatus.ready:
        # Deliberately says nothing about WHO is collecting it. On a
        # self-delivery order that is the restaurant's own rider and on a
        # routed one it is a courier, and the diner's answer to "where is my
        # food" is the same either way.
        body = f"🍲 Order {order.code} is ready and waiting to be picked up."
    elif order.status is OrderStatus.out_for_delivery:
        body = f"🛵 Order {order.code} is on its way to you."
    elif order.status is OrderStatus.completed:
        body = (
            f"✅ Order {order.code} delivered — {_rupees(order.total_paise)}. "
            f"Enjoy! Message me any time to order again."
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
