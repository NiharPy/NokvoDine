"""OrderService — turning a cart into a durable order, and emitting what happened.

Before this, `agent.py:place_order` wrote orders into a module-level `ORDERS`
dict. A diner was told "Order ND742043 confirmed" and shown a total, and the
order existed only in one process's memory: gone on restart, invisible to the
console the restaurant actually watches, invisible to a second replica. It was
the same class of bug as the in-memory cart, with worse consequences — a lost
cart is an annoyance, a lost order is food nobody cooks.

Separate from `CartService` on purpose. This *consumes* a cart rather than
extending it: an order is a different lifecycle with different rules (a placed
order cannot have its lines edited freely, a cart can), and merging them would
put "has this been sent to the kitchen?" into every cart operation.

What it does NOT duplicate is arithmetic. Totals come from
`CartService.calculate_totals`, so there is still exactly one implementation of
how a bill is computed, and the number written to `orders` is provably the same
number the diner was shown.

Every method writes the order rows and the outbox row in **one transaction**.
That is the whole architecture in one sentence: publishing is a consequence of
the write, never a precondition for it.
"""

from __future__ import annotations

import logging
import random
import string

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.cart.errors import CartError
from app.cart.service import CartService
from app.models.cart import Cart, CartStatus
from app.models.menu import MenuItem
from app.models.order import (
    LIFECYCLE,
    Order,
    OrderItem,
    OrderStatus,
    next_status,
)
from app.models.outbox import OutboxEvent
from app.orders.events import (
    EVENT_ORDER_CANCELLED,
    EVENT_ORDER_PLACED,
    EVENT_ORDER_STATUS_CHANGED,
    order_cancelled,
    order_placed,
    order_status_changed,
)
from app.taste import signals

log = logging.getLogger("nokvo.orders")


class OrderError(Exception):
    """Base for order refusals. Like `CartError`, never an HTTP status."""


class EmptyCart(OrderError):
    pass


class BelowMinimum(OrderError):
    def __init__(self, short_paise: int) -> None:
        self.short_paise = short_paise
        super().__init__(f"{short_paise} paise below the minimum order")


class OrderNotFound(OrderError):
    pass


class InvalidTransition(OrderError):
    """A status change the lifecycle does not allow."""


# What may follow what. A completed order cannot be cancelled, and a cancelled
# order cannot be completed — without this an out-of-order webhook or a
# double-tap in the console silently rewrites history.
# Before the kitchen has committed food, a diner may cancel. After, they may
# not — see `_ALLOWED` and `app/orders/lifecycle.py`.
_CANCELLABLE_FROM: frozenset[OrderStatus] = frozenset(
    {OrderStatus.new, OrderStatus.preparing}
)

# Legal transitions, derived from `LIFECYCLE` rather than written out, so adding
# a kitchen state cannot leave this table half-updated.
#
# Two rules on top of "one step forward":
#
# **Cancellation is only reachable from `new` and `preparing`.** Once food has
# left the shop there is nothing to cancel — that is a delivery problem, and
# telling a diner their order is cancelled while it is in a bag on a bike is
# worse than telling them to call. This is the business rule decided
# 2026-08-18, and it lives here so it cannot be bypassed by a caller.
#
# **Forward skips are allowed; going backwards is not.** Any *later* state in
# `LIFECYCLE` is reachable, not just the next one. A small kitchen that never
# touches `preparing` must still be able to close an order in one tap, and
# `new -> completed` was legal before these states existed — narrowing it would
# have been a console regression for no benefit. What is forbidden is moving
# backwards, which would publish a `status_changed` no consumer expects.
#
# **Nothing leaves a terminal state.** `completed` and `cancelled` are final.
# The console used to offer a "Reopen" button sending completed -> new, which
# this table has always refused — the UI was offering an action the service
# would reject. It is gone; the four-column board advances via
# `order.next_status()` so the two cannot disagree again.
_ALLOWED: dict[OrderStatus, set[OrderStatus]] = {
    **{
        status: set(LIFECYCLE[index + 1:])
        | ({OrderStatus.cancelled} if status in _CANCELLABLE_FROM else set())
        for index, status in enumerate(LIFECYCLE)
        if index + 1 < len(LIFECYCLE)
    },
    OrderStatus.completed: set(),
    OrderStatus.cancelled: set(),
}


def _code() -> str:
    """The ND###### the diner is quoted. Kept identical to agent.py's format."""
    return "ND" + "".join(random.choices(string.digits, k=6))


class OrderService:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._carts = CartService(db)

    async def place_order(
        self, restaurant_id: int, diner_wa_id: str, *, allow_below_minimum: bool = False
    ) -> Order:
        """Convert the active cart into an order. One transaction, or nothing.

        The cart is closed in the same commit as the order is created, so there
        is no window in which a diner could check the same cart out twice by
        landing on another replica.
        """
        cart = await self._carts.get_cart(restaurant_id, diner_wa_id)
        if cart is None or not cart.items:
            raise EmptyCart("There is nothing in the cart to order.")

        totals = await self._carts.calculate_totals(cart, restaurant_id)
        if not totals.meets_minimum and not allow_below_minimum:
            raise BelowMinimum(totals.minimum_paise - totals.subtotal_paise)

        names = {
            item.id: item
            for item in (
                await self._db.execute(
                    select(MenuItem).where(
                        MenuItem.id.in_([line.menu_item_id for line in cart.items])
                    )
                )
            )
            .scalars()
            .all()
        }

        order = Order(
            restaurant_id=restaurant_id,
            code=_code(),
            diner_wa_id=diner_wa_id,
            status=OrderStatus.new,
            subtotal_paise=totals.subtotal_paise,
            tax_paise=totals.tax_paise,
            delivery_paise=totals.delivery_paise,
            total_paise=totals.total_paise,
            is_demo=False,
        )
        # Snapshot, not a live reference — `OrderItem` is built for this, so a
        # menu price change next week cannot rewrite last week's bill.
        order.items = [
            OrderItem(
                menu_item_id=line.menu_item_id,
                name=names[line.menu_item_id].name
                if line.menu_item_id in names
                else "item",
                price_paise=line.unit_price_paise,
                qty=line.quantity,
                spice=(line.customizations or {}).get("spice"),
            )
            for line in cart.items
        ]
        self._db.add(order)

        # Closing the cart belongs in THIS transaction. Doing it afterwards
        # leaves a window where the order exists and the cart is still active.
        cart.status = CartStatus.ordered

        try:
            await self._db.flush()  # assigns order.id, still inside the transaction
            self._db.add(
                OutboxEvent(**order_placed(order, list(order.items)))
            )
            # The taste signal joins the SAME transaction, for the same reason
            # the outbox row does: there must be no ordering in which an order
            # exists without its signal, or a signal survives an order that
            # rolled back. `safe_enqueue` cannot raise — a personalisation
            # feature must never be able to fail an order.
            signals.safe_enqueue(
                self._db,
                signals.for_order(
                    order, [line.menu_item_id for line in order.items]
                ),
            )
            await self._db.commit()
        except IntegrityError:
            # Almost certainly the ND###### code colliding. One retry, because
            # the alternative is telling a diner their order failed over a dice
            # roll.
            await self._db.rollback()
            log.warning("order code collision, retrying once")
            return await self.place_order(
                restaurant_id, diner_wa_id, allow_below_minimum=allow_below_minimum
            )
        except Exception:
            # Anything else — a bad event payload, a dropped connection — must
            # leave the session usable and the database untouched. Without this
            # the caller inherits a dirty session whose next statement fails for
            # an unrelated-looking reason.
            await self._db.rollback()
            # NOTE for callers: a rollback expires every instance in the
            # session's identity map, including ones this method never touched.
            # After catching this, re-read anything you still need rather than
            # touching an object you were holding — an expired attribute access
            # does IO, and outside an await that surfaces as MissingGreenlet
            # instead of the error you actually care about.
            raise

        # Load `items` explicitly. The relationship is lazy by default, so a
        # caller touching `order.items` after this returns would trigger IO
        # outside the async context and raise MissingGreenlet.
        await self._db.refresh(order, attribute_names=["items"])
        log.info("order %s placed for restaurant %s", order.code, restaurant_id)
        return order

    async def set_status(
        self, restaurant_id: int, code: str, status: OrderStatus
    ) -> Order:
        """Move an order through its lifecycle, emitting the change."""
        order = await self._owned(restaurant_id, code)
        if status is order.status:
            return order  # idempotent: the console can double-tap safely
        if status not in _ALLOWED[order.status]:
            raise InvalidTransition(
                f"{order.code} is {order.status.value} and cannot become {status.value}"
            )

        previous = order.status
        order.status = status
        if status is OrderStatus.completed:
            from datetime import UTC, datetime

            order.completed_at = datetime.now(UTC)

        self._db.add(
            OutboxEvent(
                **(
                    order_cancelled(order)
                    if status is OrderStatus.cancelled
                    else order_status_changed(order, previous)
                )
            )
        )
        await self._db.commit()
        await self._db.refresh(order)
        return order

    async def cancel(self, restaurant_id: int, code: str) -> Order:
        return await self.set_status(restaurant_id, code, OrderStatus.cancelled)

    async def get(self, restaurant_id: int, code: str) -> Order:
        return await self._owned(restaurant_id, code)

    async def _owned(self, restaurant_id: int, code: str) -> Order:
        order = (
            await self._db.execute(
                select(Order)
                .where(Order.code == code, Order.restaurant_id == restaurant_id)
                .options(selectinload(Order.items))
            )
        ).scalar_one_or_none()
        # Same 404-for-both rule as the rest of the tenant-scoped code: not
        # found and not yours are indistinguishable to a caller.
        if order is None:
            raise OrderNotFound(f"order {code} not found")
        return order


__all__ = [
    "BelowMinimum",
    "EmptyCart",
    "EVENT_ORDER_CANCELLED",
    "EVENT_ORDER_PLACED",
    "EVENT_ORDER_STATUS_CHANGED",
    "InvalidTransition",
    "OrderError",
    "OrderNotFound",
    "OrderService",
    "CartError",
]
