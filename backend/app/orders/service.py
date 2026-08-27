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
import secrets
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.cart.errors import CartError
from app.cart.service import CartService
from app.models.cart import Cart, CartStatus
from app.models.menu import MenuItem
from app.models.restaurant import Restaurant
from app.models.order import (
    LIFECYCLE,
    CancelledBy,
    RejectionReason,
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
from app.orders import notify
from app.orders.admission import Admission, check as admission_check
from app.taste import signals

log = logging.getLogger("nokvo.orders")


def _utcnow() -> datetime:
    return datetime.now(UTC)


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


class NotAdmissible(OrderError):
    """The restaurant cannot serve this order right now.

    Carries the diner-facing sentence from `app/orders/admission.py`, because
    the whole point of refusing is to say something the diner can act on.
    """

    def __init__(self, admission: Admission) -> None:
        super().__init__(admission.message)
        self.admission = admission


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


# Crockford's base32: the digits and uppercase letters MINUS I, L, O and U.
# Excluded on purpose — I/1, L/1 and O/0 are the pairs people confuse when a
# code is read down a phone or typed from a WhatsApp message, and U is dropped
# so a random draw cannot spell something unfortunate. 32 symbols, all of them
# unambiguous out loud.
_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"

# Seven symbols is 32**7 = 34,359,738,368 codes.
#
# It was six DIGITS, which is 10**6 — a million codes for a table meant to hold
# orders forever. That is not a large number and it is not a "someday" problem:
# collision probability per insert is `rows / space`, so at 100k lifetime orders
# across the platform one insert in ten already collided, and each collision
# costs a full retry of `place_order` — the admission checks, the cart re-read,
# four more queries. At a million rows the space is exhausted and no retry can
# ever succeed. Order codes are financial records; they are never deleted, so
# the space only ever fills.
#
# 34 billion puts the same platform at a 1-in-34,000 collision rate after a
# MILLION orders. The retry below stops being a load-bearing part of placing an
# order and goes back to being what it reads like: a guard against the
# impossible.
_CODE_SYMBOLS = 7


def _code() -> str:
    """The ND-code the diner is quoted, e.g. `ND3F7K2QA`.

    The `ND` prefix is load-bearing, not decoration: `agent.py` recognises a
    tapped order code by `startswith("ND")` when a diner picks from a list of
    their cancellable orders. Widening the suffix keeps that test true.

    `secrets` rather than `random`: an order code is a semi-public identifier,
    and `random` is a Mersenne Twister whose future output is derivable from
    enough past values. Nothing here depends on codes being unguessable — every
    lookup is scoped to a restaurant and sits behind `diner_api_key` — but a
    predictable identifier is a liability that costs nothing to avoid.
    """
    return "ND" + "".join(secrets.choice(_ALPHABET) for _ in range(_CODE_SYMBOLS))


# Retries of a colliding code before giving up. Three is already generous at
# 32**7: reaching it means something other than luck is wrong, and looping
# harder would only bury the evidence.
_MAX_CODE_ATTEMPTS = 3


def _is_code_collision(exc: IntegrityError) -> bool:
    """Is this the unique index on `orders.code`, and not some other constraint?

    Matched on the constraint name rather than the exception type because
    `IntegrityError` covers every constraint on the table. Postgres names the
    index in its message (`ix_orders_code`); SQLite spells the same violation
    `UNIQUE constraint failed: orders.code`. Both are checked so the offline
    suite exercises the real path rather than a mocked one.
    """
    detail = str(getattr(exc, "orig", exc)).lower()
    return "ix_orders_code" in detail or "orders.code" in detail


class OrderService:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db
        self._carts = CartService(db)

    async def place_order(
        self,
        restaurant_id: int,
        diner_wa_id: str,
        *,
        allow_below_minimum: bool = False,
        attempt: int = 0,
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

        # Can this restaurant serve it AT ALL, right now? Checked before
        # anything is written, so a refusal leaves no trace and no half-order.
        # Until this existed an order could be placed at 3am, or for a dish that
        # sold out an hour after it went into the cart.
        await self._admit(restaurant_id, cart)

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
        except IntegrityError as exc:
            await self._db.rollback()
            # Retry ONLY a code collision. This used to retry every
            # IntegrityError, which meant a genuine constraint failure — a bad
            # foreign key, a null where one is required — was re-attempted as
            # though it were a dice roll, and then surfaced as a recursion
            # error instead of as itself.
            if not _is_code_collision(exc):
                raise
            if attempt >= _MAX_CODE_ATTEMPTS:
                # Unreachable short of the code space being exhausted, which is
                # the failure this widening exists to prevent. Say so plainly
                # rather than recursing until Python stops us.
                log.error(
                    "order code collided %d times for restaurant %s; "
                    "the code space may be exhausted",
                    attempt + 1, restaurant_id,
                )
                raise
            log.warning(
                "order code collision (attempt %d), retrying", attempt + 1
            )
            return await self.place_order(
                restaurant_id,
                diner_wa_id,
                allow_below_minimum=allow_below_minimum,
                attempt=attempt + 1,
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

    async def _admit(self, restaurant_id: int, cart) -> None:  # noqa: ANN001
        """Raise `NotAdmissible` if this order cannot be served right now."""
        restaurant = await self._db.get(Restaurant, restaurant_id)
        if restaurant is None:
            raise OrderError("Unknown restaurant.")

        # Availability is re-read HERE, not trusted from when the item went into
        # the cart. A cart can be an hour old, and `CartService` checked
        # availability at add time — accepting an order for something since sold
        # out is a phone call the restaurant has to make.
        item_ids = [line.menu_item_id for line in cart.items]
        gone = (
            (
                await self._db.execute(
                    select(MenuItem.name).where(
                        MenuItem.id.in_(item_ids),
                        MenuItem.available.is_(False),
                    )
                )
            )
            .scalars()
            .all()
        )

        live = 0
        if restaurant.max_concurrent_orders:
            live = (
                await self._db.execute(
                    select(func.count())
                    .select_from(Order)
                    .where(
                        Order.restaurant_id == restaurant_id,
                        Order.status.in_(
                            (OrderStatus.new, OrderStatus.preparing)
                        ),
                    )
                )
            ).scalar_one()

        verdict = admission_check(
            restaurant_name=restaurant.name,
            opens_at=restaurant.opens_at,
            closes_at=restaurant.closes_at,
            timezone=restaurant.timezone,
            accepts_orders=restaurant.accepts_orders,
            max_concurrent_orders=restaurant.max_concurrent_orders,
            live_order_count=live,
            unavailable_names=list(gone),
        )
        if not verdict.allowed:
            log.info(
                "refused order for restaurant %s: %s",
                restaurant_id, verdict.refusal.value if verdict.refusal else "?",
            )
            raise NotAdmissible(verdict)

    async def _queue_notification(self, order: Order) -> None:
        """Queue the diner's message in the CALLER'S transaction.

        Deliberately not committed here: it belongs to the same unit of work as
        the status change, so there is no ordering in which the order moves and
        the message is lost, or the message goes out for a change that rolled
        back.

        A duplicate is refused by `notifications.event_key` rather than checked
        for — the same mechanism as the inbound side, one layer out.
        """
        restaurant = await self._db.get(Restaurant, order.restaurant_id)
        if restaurant is None:
            return
        message = notify.for_status_change(
            order, restaurant.name, restaurant.prep_time_minutes
        )
        if message is not None:
            self._db.add(message)

    async def set_status(
        self,
        restaurant_id: int,
        code: str,
        status: OrderStatus,
        *,
        reason: "RejectionReason | None" = None,
        by: CancelledBy | None = None,
    ) -> Order:
        """Move an order through its lifecycle, emitting the change.

        `reason` and `by` are recorded on a cancellation. Before they existed a
        cancelled order said nothing about who ended it or why, which made the
        22.8-hour backlog of 2026-08-19 unanalysable after the fact — and left
        the diner with "cancelled" and no explanation.
        """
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
            order.completed_at = _utcnow()
        # The moment the restaurant took responsibility. NULL is what the SLA
        # sweeper looks for, and the only condition under which it may cancel.
        if status is OrderStatus.preparing and order.accepted_at is None:
            order.accepted_at = _utcnow()
        if status is OrderStatus.cancelled:
            # Default to the restaurant: the console is the only caller that
            # does not name an actor, and it is the restaurant using it.
            order.cancelled_by = by or order.cancelled_by or CancelledBy.restaurant
            if reason is not None:
                order.cancellation_reason = reason.value

        self._db.add(
            OutboxEvent(
                **(
                    order_cancelled(order)
                    if status is OrderStatus.cancelled
                    else order_status_changed(order, previous)
                )
            )
        )
        # Same transaction as the status change and the event. Three writes, one
        # unit of work: the analytics stream, the diner's phone, and the row
        # they both describe.
        await self._queue_notification(order)
        await self._db.commit()
        await self._db.refresh(order)
        return order

    async def cancel(
        self,
        restaurant_id: int,
        code: str,
        *,
        by: CancelledBy = CancelledBy.diner,
        reason: str | None = None,
    ) -> Order:
        """Cancel, attributing it. Defaults to the diner, because this is the
        path `OrderLifecycle` uses and a diner asking is the common case."""
        order = await self.set_status(
            restaurant_id, code, OrderStatus.cancelled, by=by
        )
        if reason and not order.cancellation_reason:
            order.cancellation_reason = reason
            await self._db.commit()
        return order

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
