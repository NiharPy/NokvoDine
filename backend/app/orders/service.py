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
from app.core.observability import INVOICE_FAILURES, ORDERS
from app.cart.options import needs_customization
from app.cart.spice import SPICE_GROUP_TITLE
from app.cart.service import CartService
from app.dine_in import sittings
from app.invoicing import service as invoicing
from app.models.address import DinerAddress
from app.models.cart import Cart, CartStatus
from app.models.delivery import CourierAccount, Delivery, DeliveryStatus
from app.models.menu import MenuItem
from app.models.restaurant import Restaurant
from app.models.order import (
    LIFECYCLE,
    CancelledBy,
    FulfilmentMode,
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
from app.menu import inventory
from app.orders.admission import (
    Admission,
    check as admission_check,
    short_portions as short_portions_refusal,
)
from app.taste import signals

log = logging.getLogger("nokvo.orders")


def _spice_of(line) -> str | None:
    """The spice level on a cart line, however it was chosen.

    TWO VOCABULARIES, ONE COLUMN. A line customized through the reply-button
    picker or the stdlib demo agent carries `{"spice": "hot"}`; one customized
    through an option group carries `{"<group id>": "<option id>"}` and names
    the level in its `options` snapshot. `OrderItem.spice` has five readers that
    predate groups — the outbox payload, reorder, the console, the diner API and
    root `agent.py` — so it keeps being written from whichever vocabulary the
    line actually used.
    """
    legacy = (line.customizations or {}).get("spice")
    if legacy:
        return str(legacy)[:16]

    for chosen in line.options or []:
        if str(chosen.get("group", "")).strip().lower() == SPICE_GROUP_TITLE.lower():
            return str(chosen.get("name", ""))[:16].lower() or None
    return None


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


class IncompleteOptions(OrderError):
    """A line still has a required question unanswered.

    Reachable only from the catalog path, which adds first and asks after. The
    message names the question and the dish, because "something is missing" on
    a five-line order is not an answer anybody can act on.
    """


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
#
# `ready` IS CANCELLABLE, and that is the rule applied rather than widened. The
# reason cancellation stops is "once food has left the shop there is nothing to
# cancel" — and at `ready` it has not left; it is sitting on the pass waiting
# for a rider. Excluding it would mean a kitchen that taps Ready by mistake can
# never take it back, which is a regression on what `preparing` allows today.
#
# Cancelling from here also cancels any open delivery run and revokes the
# rider's link — `app/self_delivery/runs.py`.
_CANCELLABLE_FROM: frozenset[OrderStatus] = frozenset(
    {OrderStatus.new, OrderStatus.preparing, OrderStatus.ready}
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
def status_is_acceptance(status: OrderStatus) -> bool:
    """Has the restaurant taken responsibility for this order?

    Anything forward of `new` that is not a cancellation. Written as a question
    rather than `status is preparing` because forward skips are legal — a small
    kitchen closing an order in one tap has accepted it just as much as one that
    walks every state.
    """
    return status in LIFECYCLE and status is not OrderStatus.new


_ALLOWED: dict[OrderStatus, set[OrderStatus]] = {
    # ⚠️ **WRITTEN OUT, BECAUSE `pending_payment` IS NOT IN `LIFECYCLE`.** The
    # comprehension below derives the kitchen's path; this state is what comes
    # before that path exists, so it has no index to derive from.
    #
    # Only two ways out, and both are one-way:
    #
    #   -> new         the payment succeeded. ⚠️ THIS TRANSITION IS WHAT SENDS
    #                  THE ORDER TO THE KITCHEN — it is what publishes the
    #                  outbox event a console is waiting on. Nothing else may
    #                  write `new` onto an order that was never paid for.
    #   -> cancelled   the payment failed for good, or the diner walked away.
    #
    # There is deliberately no path back INTO `pending_payment`. A paid order
    # cannot become unpaid; a refund is recorded on the order, not by moving it
    # backwards into a state a kitchen has already seen it leave.
    OrderStatus.pending_payment: {OrderStatus.new, OrderStatus.cancelled},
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
        address: DinerAddress | None = None,
        allow_below_minimum: bool = False,
        delivery_paise_override: int | None = None,
        attempt: int = 0,
    ) -> Order:
        """Convert the active cart into an order. One transaction, or nothing.

        The cart is closed in the same commit as the order is created, so there
        is no window in which a diner could check the same cart out twice by
        landing on another replica.

        `address` IS OPTIONAL HERE AND REQUIRED ONE LAYER UP, which is a
        deliberate split. `app/chat/navigation.py` will not reach this function
        without one — a WhatsApp order always knows where it is going. But
        `POST /api/diner/order` and the stdlib demo agent (README §5/§6) have
        placed addressless orders since before this column existed, and making
        the argument mandatory here would break them at import time to enforce
        a rule that belongs to the conversation, not to the ledger.

        When it is supplied it is COPIED, never referenced. See
        `app/chat/address.py:snapshot`.

        `delivery_paise_override` IS THE COURIER'S QUOTE, and it is handed
        straight to `calculate_totals` rather than applied here — so the order's
        `delivery_paise` and `total_paise` are still produced by the one
        function that produces every bill. Nothing on this path adds it up
        itself. Null on every other caller, which is every path that never
        collected an address and therefore could not be quoted.

        ⚠️ AND IT IS IGNORED FOR A SELF-DELIVERING KITCHEN, WHICH IS EVERY
        KITCHEN (README §145/§146). Their fee is `rate × distance`, computed
        from `address` below, so an override cannot move it — see
        `CartService.calculate_totals`. An addressless order therefore has no
        delivery line at all: `POST /api/diner/order` and the stdlib demo have
        placed those since before this column existed, and charging them a
        distance nobody measured would be inventing one.
        """
        # ⚠️ LOCKED, BECAUSE CLOSING THE CART IS NOT ENOUGH ON ITS OWN. The
        # order and the `ordered` transition share a transaction, so nothing can
        # check the same cart out AFTERWARDS — but two placements that start at
        # the same instant both read an active cart and both write an order,
        # and `uq_active_cart_per_diner` cannot stop them because it is partial
        # and neither row is left active. The WhatsApp path is serialised twice
        # over (a `wamid` claim and a `FOR UPDATE` on the session); this is the
        # guard `POST /api/diner/order` never had.
        cart = await self._carts.get_cart(
            restaurant_id, diner_wa_id, for_update=True
        )
        if cart is None or not cart.items:
            raise EmptyCart("There is nothing in the cart to order.")

        # ⚠️ `address` GOES TO THE TOTALS, NOT JUST INTO THE ORDER'S COLUMNS.
        # Since README §146 a self-delivering kitchen charges per kilometre, so
        # the bill depends on where this is going — and this is the last moment
        # anything can be priced. Handing the address to `calculate_totals` is
        # what makes the delivery line on the order the same number the diner
        # confirmed, rather than the ₹0 an addressless cart shows.
        totals = await self._carts.calculate_totals(
            cart,
            restaurant_id,
            delivery_paise_override=delivery_paise_override,
            address=address,
        )
        if not totals.meets_minimum and not allow_below_minimum:
            raise BelowMinimum(totals.minimum_paise - totals.subtotal_paise)

        # EVERY REQUIRED QUESTION ANSWERED. Checked here rather than at add
        # time because the catalog flow deliberately adds an incomplete line and
        # asks afterwards — the payload carried the dish, and a Meta catalog
        # product has no variations to carry the answer. A cart may be
        # incomplete; an order may not.
        for line in cart.items:
            pending = await needs_customization(
                self._db, line.menu_item_id, line.customizations
            )
            if pending is not None:
                name = (
                    await self._db.get(MenuItem, line.menu_item_id)
                )
                raise IncompleteOptions(
                    f"Before I can send this: {pending.title.lower()} for the "
                    f"{name.name if name else 'dish'}?"
                )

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

        # Who to name against each line, on a dine-in round. One query for the
        # whole sitting rather than one per line — see `sittings.labels`.
        #
        # ⚠️ **EMPTY OFF THE DINE-IN PATH, NOT "UNKNOWN".** A delivery order has
        # one diner, named on the order itself, so there is no per-line question
        # to answer and `ordered_by_*` stays NULL.
        orderers: dict[str, str] = {}
        if totals.table_sitting_id is not None:
            orderers = await sittings.labels(self._db, totals.table_sitting_id)

        # ⚠️ **AN ORDER IS BORN UNPAID WHERE DINER PAYMENTS ARE ON, AND NO
        # KITCHEN SEES IT UNTIL CASHFREE SAYS OTHERWISE.** `payments.enabled`
        # requires the deployment switch, the pilot list AND a settlement
        # account on this restaurant, because a kitchen missing any of them
        # would otherwise stop receiving orders entirely — every one of them
        # parked in `pending_payment`, invisible, and the first symptom a quiet
        # day. Where it is off, `new` is exactly what it always was.
        from app.core.config import settings
        from app.orders import payments

        db_restaurant = await self._db.get(Restaurant, restaurant_id)
        # ⚠️ **A DINE-IN ROUND IS NEVER BORN UNPAID, WHATEVER THE FLAG SAYS
        # (§205).** The mode decides this one, not the deployment switch, and
        # the reason is what a round IS: a table orders starters, then mains,
        # then dessert, and the kitchen cooks each one as it arrives. Parking a
        # round in `pending_payment` would mean a waiter asking for a card
        # between courses — and `pending_payment` is invisible to the kitchen,
        # so the food would never be cooked at all.
        #
        # The money is collected once, at the end, when staff settle the table:
        # `app/dine_in/sittings.py:settle`. Delivery and collection are
        # untouched — they pay before the kitchen starts, which is §124's rule
        # and the whole reason `payments.enabled` exists.
        # §230: the kitchen's own term, not the deployment's. A restaurant that
        # charges per round and one that runs a tab cannot both be right about a
        # single switch, and this decides whether the order is born `new` or
        # `pending_payment` — i.e. whether the kitchen can see it.
        on_the_tab = (
            db_restaurant is not None
            and db_restaurant.dine_in_running_tab
            and totals.mode is FulfilmentMode.dine_in
        )
        born = (
            OrderStatus.pending_payment
            if db_restaurant is not None
            and payments.enabled(db_restaurant)
            and not on_the_tab
            else OrderStatus.new
        )

        order = Order(
            restaurant_id=restaurant_id,
            code=_code(),
            diner_wa_id=diner_wa_id,
            status=born,
            subtotal_paise=totals.subtotal_paise,
            tax_paise=totals.tax_paise,
            # ⚠️ FROZEN WITH THE MONEY IT DESCRIBES. The tax invoice's
            # taxable value is `subtotal − tax` for an inclusive menu and
            # `subtotal` for an exclusive one; reading the restaurant's
            # CURRENT flag at invoice time would restate an issued document
            # every time somebody flipped a switch.
            tax_included=totals.tax_included,
            delivery_paise=totals.delivery_paise,
            #: ⚠️ FROZEN FROM THE TOTALS, WHICH READ IT OFF THE CART. Taking it
            #: from the cart directly would be a second reader of the same
            #: answer, and the one that could disagree with the bill: these
            #: totals are what priced the order, and the mode is what decided
            #: whether they carried a delivery line. One source, one moment.
            #:
            #: ⚠️ AND IT IS STORED RATHER THAN DERIVED FROM THE ADDRESS. A
            #: delivery nobody could geocode also lands with no address; see
            #: `FulfilmentMode`.
            # ⚠️ **`totals.mode`, NOT `totals.takeaway`, AND THE TWO STOPPED
            # BEING INTERCHANGEABLE AT §190.** This read `takeaway if
            # totals.takeaway else delivery`, which was exactly right while
            # "nobody is delivering this" had one meaning. Dine-in is the second
            # one, and that expression would have labelled every table's round a
            # COLLECTION — telling a diner to come and fetch food they are
            # sitting next to, and putting the collection wording on the ticket
            # of somebody who never left their chair.
            fulfilment_mode=totals.mode,
            #: Which sitting this round belongs to, or None off the dine-in
            #: path. Carried on the totals so this does not re-read the cart.
            table_sitting_id=totals.table_sitting_id,
            # ⚠️ **`platform_fee_paise`, NOT `service_paise`, AND THE TWO ARE
            # DIFFERENT ON PURPOSE.** This column is NOKVO's revenue and must
            # carry the fee even when the diner was charged nothing for it —
            # `restaurant_share_paise()` is `total − service`, so this number
            # is what actually moves the money out of the kitchen's share.
            #
            # `totals.service_paise` is the DINER's charge and is zero on a
            # kitchen that bears the fee. Writing it here would hand NOKVO ₹0
            # and the restaurant the whole total: a silent revenue loss with no
            # symptom anywhere, on exactly the orders this feature creates.
            # `tests/cart/test_platform_fee.py` pins it.
            service_paise=totals.platform_fee_paise,
            #: Frozen, so a receipt reprinted after the owner flips the switch
            #: still describes the bill the diner actually paid.
            fee_borne_by_restaurant=totals.fee_borne_by_restaurant,
            total_paise=totals.total_paise,
            is_demo=False,
            **(address.snapshot() if address is not None else {}),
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
                # THE LINE THAT USED TO LOSE EVERYTHING. Until options existed
                # this was the only customization column, so the cart's whole
                # dict was projected down to one string and every other choice a
                # diner made — and paid for — was dropped between the cart and
                # the kitchen ticket. It is now written FROM the spice group by
                # `_spice_of` rather than instead of the rest.
                spice=_spice_of(line),
                options=list(line.options or []),
                options_paise=line.options_paise or 0,
                # Who ordered it, snapshotted for the reason every other column
                # on this row is: the kitchen ticket prints "Biryani ×1 · Nihar"
                # so a plate reaches the right person at a table of six, and a
                # ticket reprinted after the cart is gone must still say it.
                #
                # `None` rather than `""` off the dine-in path, because the
                # question does not arise: the whole order has one diner, named
                # on the order itself. The empty string is the CART's sentinel
                # for "the cart's own diner" and means nothing here.
                ordered_by_wa_id=line.added_by_wa_id or None,
                ordered_by_name=(
                    orderers.get(line.added_by_wa_id)
                    if line.added_by_wa_id
                    else None
                ),
            )
            for line in cart.items
        ]
        self._db.add(order)

        # Closing the cart belongs in THIS transaction. Doing it afterwards
        # leaves a window where the order exists and the cart is still active.
        cart.status = CartStatus.ordered

        try:
            await self._db.flush()  # assigns order.id, still inside the transaction

            # ⚠️ **PORTIONS ARE TAKEN HERE, AFTER THE FLUSH AND INSIDE THIS
            # TRANSACTION.** After, because every movement row names the order
            # that caused it and `order.id` does not exist until the flush —
            # a ledger whose sales cannot be traced to an order would not
            # answer the question it exists for.
            #
            # Inside, because that is what makes the reservation exact in both
            # directions. A shortfall raises, the transaction rolls back, and
            # the counter is untouched — so a refusal still leaves no trace,
            # exactly as `_admit` promises one line up. And an order that dies
            # later for any other reason gives its portions back for free,
            # including down the code-collision retry path below, which rolls
            # back and re-enters this method.
            #
            # ⚠️ SUMMED PER DISH, NOT PER LINE. One cart can hold the same dish
            # twice — "biryani mild" and "biryani hot" are two lines over one
            # counter — and reserving line by line would let the pair oversell
            # between themselves, each passing a test the other had already
            # spent.
            wanted: dict[int, int] = {}
            for line in cart.items:
                wanted[line.menu_item_id] = (
                    wanted.get(line.menu_item_id, 0) + line.quantity
                )
            shortfalls = await inventory.reserve(
                self._db, wanted, order_id=order.id
            )
            if shortfalls:
                log.info(
                    "refused order for restaurant %s: SHORT_PORTIONS (%s)",
                    restaurant_id,
                    ", ".join(
                        f"{s.name} {s.wanted}>{s.remaining}" for s in shortfalls
                    ),
                )
                raise NotAdmissible(short_portions_refusal(shortfalls))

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
                # Carried through the retry. Dropping it here would place the
                # retried order with no delivery address, and only for the one
                # order in 34,000 that collides — which is precisely the bug
                # nobody would ever reproduce.
                address=address,
                allow_below_minimum=allow_below_minimum,
                # Same reasoning as the address one line up: a retry that
                # silently reverted to the flat fee would bill the diner a
                # different number from the one they just confirmed, once in
                # 34,000 orders.
                delivery_paise_override=delivery_paise_override,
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

    async def _queue_delivery(self, order: Order, previous: OrderStatus) -> None:
        """Ask for a courier by writing a row, in the CALLER'S transaction.

        ⚠️ THE TRIGGER IS THE FIRST TRANSITION OUT OF `new` THAT IS NOT A
        CANCELLATION — not specifically `preparing`. `_ALLOWED` permits forward
        skips, so `new → out_for_delivery` and `new → completed` are real moves
        a console can make, and hooking `preparing` alone would mean a kitchen
        that skips ahead dispatches nothing at all.

        AND IT HOOKS THE TRANSITION, NOT THE CALL. `set_status` returns early
        when the status is unchanged, so a double-tapped accept never arrives
        here — which is what stops one order getting two couriers, with the
        partial unique index on `deliveries` as the second line of defence.

        ⚠️ NO NETWORK IN HERE. Booking is `DeliveryDispatcher`'s job; this
        writes a `pending` row beside the status change and the event. An
        inline Uber call would put a third party's latency behind the console's
        accept button and could fail *after* the diner has been told the
        kitchen is cooking. Publishing is a consequence of the write, never a
        precondition for it — `app/models/outbox.py:3-5`.
        """
        if previous is not OrderStatus.new or order.status is OrderStatus.cancelled:
            return

        if not (order.delivery_address_text or order.delivery_lat is not None):
            # Two of the three placement paths never ask for an address
            # (`app/catalog/intake.py`, `app/api/diner.py`). A dropoff nobody
            # collected cannot be quoted, let alone driven to, so those orders
            # keep the restaurant's own rider and the flat fee.
            return

        # ⚠️ THE SWITCH THAT TURNS THE ROUTER OFF. Checked before the courier
        # lookup, because a restaurant on self-delivery may well still HAVE
        # enabled courier accounts — switching to your own rider for the
        # evening should not require tearing down credentials you will want
        # back tomorrow. Reading the accounts first and this second would
        # dispatch a courier for a kitchen that has a driver standing in it.
        restaurant = await self._db.get(Restaurant, order.restaurant_id)
        if restaurant is not None and restaurant.self_delivery:
            return

        if not await self._has_courier(order.restaurant_id):
            return

        # ⚠️ A THIRD CHEAP GUARD, beside the address and the courier account,
        # and for their reason: without it every order on an empty wallet
        # accumulates a delivery that was always going to fail, and the console
        # fills with red that says nothing new.
        #
        # `order.delivery_paise` is what the DINER was shown, which is the only
        # number that exists at this moment — the courier has not been asked yet.
        # The real check happens again in `DeliveryDispatcher._book` against a
        # live quote, because the balance can be healthy now and empty by the
        # time that runs.
        #
        # ⚠️ A RESTAURANT WITH NO WALLET PASSES. It is not on the prepaid model
        # and dispatches exactly as it did before — `app/wallet/service.py`.
        from app.wallet.service import can_dispatch

        if not await can_dispatch(
            self._db, order.restaurant_id, order.delivery_paise or 0
        ):
            log.info(
                "order %s not dispatched: delivery wallet cannot cover it",
                order.code,
            )
            return

        self._db.add(
            Delivery(
                order_id=order.id,
                restaurant_id=order.restaurant_id,
                status=DeliveryStatus.pending,
            )
        )

    async def _queue_self_delivery(self, order: Order, previous: OrderStatus) -> None:
        """The restaurant's OWN rider, in the caller's transaction. No network.

        ⚠️ THIS IS NOT `_queue_delivery`, AND THE TWO ARE MUTUALLY EXCLUSIVE.
        That one asks a courier; this one asks the person standing in the
        kitchen. `Restaurant.self_delivery` decides which, and README §56 is
        emphatic that a self-delivery order writes no `deliveries` row at all —
        so these are two hooks rather than two branches of one, and neither can
        quietly acquire the other's behaviour.

        ⚠️ THE TRIGGER IS THE TRANSITION INTO `ready`, WHICH IS NOT WHERE THE
        COURIER HOOK FIRES. A courier is booked the moment the kitchen accepts,
        because an aggregator needs the lead time to send somebody. A rider is
        already here; telling them twenty minutes early only means a link going
        stale on a phone while the food is still in a pan. `ready` is the first
        moment the message is true.

        And it hooks the TRANSITION, not the call — `set_status` returns early
        when the status is unchanged, so a double-tapped "Food ready" writes one
        run, with `uq_live_run_per_order` as the second line of defence.

        A FORWARD SKIP PAST `ready` DELIBERATELY OFFERS NOTHING. A kitchen that
        taps straight from `preparing` to `out_for_delivery` has just said the
        food already left, and messaging a rider a link to start a delivery
        that is under way would be nonsense. That is the opposite of
        `_queue_delivery`'s reasoning, where a skip still needs a courier, and
        the difference is that this hook's whole purpose is to catch the moment
        BETWEEN the two states.
        """
        if order.status is not OrderStatus.ready:
            if order.status is OrderStatus.cancelled:
                # An order can be cancelled from `ready` — a rider may already
                # be holding a live link — so the revocation belongs in the same
                # transaction as the cancellation. `runs.cancel_for_order` does
                # not commit.
                from app.self_delivery import runs

                await runs.cancel_for_order(self._db, order.id)
            return

        from app.self_delivery import runs

        await runs.offer(self._db, order)

    async def _has_courier(self, restaurant_id: int) -> bool:
        """Whether a `pending` row could ever become a booking.

        Without this, every restaurant on the platform — not one of which has a
        courier account today — collects a delivery row per order for the
        dispatcher to fail and the console to display.

        THE CIRCUIT BREAKER IS DELIBERATELY NOT CONSULTED. An open circuit is a
        ten-minute outage, and the row is picked up by a loop that will still be
        running when it closes; refusing to write one here would turn a passing
        outage into orders that are permanently undispatchable.
        """
        found = await self._db.execute(
            select(CourierAccount.id)
            .where(
                CourierAccount.restaurant_id == restaurant_id,
                CourierAccount.enabled.is_(True),
            )
            .limit(1)
        )
        return found.scalar_one_or_none() is not None

    async def _queue_notification(
        self, order: Order, previous: OrderStatus | None = None
    ) -> None:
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

        # ⚠️ **PAYING IS A TRANSITION, NOT A STATUS, AND `new` DELIBERATELY
        # EARNS NO MESSAGE.** Before diner payments, `CartNavigation.place`
        # told the diner their order was with the kitchen, so `_KINDS` has no
        # entry for `new` — they already had the confirmation. With payments
        # on, placement sends a PAYMENT LINK instead, and without this the
        # diner pays and hears nothing at all until the kitchen starts cooking.
        #
        # ⚠️ ONLY FROM `pending_payment`. An order born `new` on the unpaid
        # path still has its placement confirmation and must not get a second.
        if (
            previous is OrderStatus.pending_payment
            and order.status is OrderStatus.new
        ):
            self._db.add(
                notify.payment_received(
                    order, restaurant.name, restaurant.prep_time_minutes
                )
            )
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
        only_from: "frozenset[OrderStatus] | None" = None,
    ) -> Order:
        """Move an order through its lifecycle, emitting the change.

        `reason` and `by` are recorded on a cancellation. Before they existed a
        cancelled order said nothing about who ended it or why, which made the
        22.8-hour backlog of 2026-08-19 unanalysable after the fact — and left
        the diner with "cancelled" and no explanation.

        ⚠️ **`only_from` NARROWS `_ALLOWED` FOR ONE CALLER, AND IT IS CHECKED
        UNDER THE LOCK.** `_ALLOWED` says what an order may do; it does not say
        who may ask. A diner may cancel only before the kitchen accepts, but
        `preparing -> cancelled` is legal — a restaurant does it all day — so
        the diner's narrower window cannot be expressed as a transition rule.

        Checking it against a row read a moment earlier is a race with money on
        both sides: the kitchen taps Accept, `split_on_accept` sends the
        restaurant its share, and the diner's cancel lands on an order that is
        already cooking and already paid out. The row is therefore read FOR
        UPDATE and the window re-checked against what is committed now, so the
        two taps serialise and the loser is told the truth.
        """
        order = await self._owned(restaurant_id, code, for_update=only_from is not None)
        if status is order.status:
            return order  # idempotent: the console can double-tap safely
        if only_from is not None and order.status not in only_from:
            raise InvalidTransition(
                f"{order.code} is {order.status.value} and can no longer be "
                f"cancelled from there"
            )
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
        # ⚠️ **PORTIONS COME BACK ONLY IF THE KITCHEN NEVER ACCEPTED THE
        # ORDER**, and `accepted_at IS NULL` is that test — the same line the
        # SLA sweeper uses to decide what it is allowed to touch, chosen here
        # for the same reason. Once a restaurant has taken responsibility the
        # food is being made, and crediting the counter would put a dish back
        # on the menu that no longer exists in the kitchen: the exact phone
        # call portions exist to prevent. An order cancelled while cooking
        # keeps its portions spent, which is a deliberate and conservative
        # loss. `previous` rather than `order.status`, because the status has
        # already been moved above.
        #
        # In this transaction, because the credit and the cancellation are one
        # fact. A separate commit would leave a cancelled order whose portions
        # were never returned if the process died between the two.
        if status is OrderStatus.cancelled and order.accepted_at is None:
            await inventory.restore_for_order(self._db, order.id)

        # Same transaction as the status change and the event. Four writes, one
        # unit of work: the analytics stream, the diner's phone, the courier
        # request, and the row they all describe.
        await self._queue_notification(order, previous)
        await self._queue_delivery(order, previous)
        await self._queue_self_delivery(order, previous)
        await self._issue_invoice(order, status)
        await self._db.commit()
        # ⚠️ AFTER THE COMMIT, SO THE COUNTER CANNOT DISAGREE WITH THE DATABASE.
        # Incrementing beside `order.status = status` above would count
        # transitions that a later failure in this unit of work rolled back —
        # a metric that says more orders were accepted than exist.
        ORDERS.labels(status=status.value).inc()
        await self._db.refresh(order)
        await self._settle_money(order, previous)
        return order

    async def _settle_money(self, order: Order, previous: OrderStatus) -> None:
        """Send the kitchen its share, or give the diner theirs back.

        ⚠️ **AFTER THE COMMIT, NEVER INSIDE IT.** These are network calls to
        Cashfree, and `_queue_delivery` states the rule they would otherwise
        break: no network in a unit of work. A gateway timing out must not roll
        back a status change a kitchen has already acted on.

        ⚠️ AND THE SPLIT TRIGGER IS THE FIRST TRANSITION OUT OF `new` THAT IS
        NOT A CANCELLATION — the same rule, and the same wording, as
        `_queue_delivery`. A kitchen that taps straight from `new` to
        `completed` has still accepted the order, and must still be paid;
        keying on `preparing` alone would never settle those.

        ⚠️ NEITHER CALL RAISES. `payments` records its own failures on the row,
        because money owed to somebody must survive a log rotation.
        """
        from app.orders import payments

        if previous is OrderStatus.new and status_is_acceptance(order.status):
            await payments.split_on_accept(self._db, order)
        elif order.status is OrderStatus.cancelled:
            await payments.refund_for(
                self._db, order, reason=order.cancellation_reason or ""
            )

    async def _issue_invoice(self, order: Order, status: OrderStatus) -> None:
        """The tax invoice, in the same transaction as the completion.

        ⚠️ AT COMPLETION, WHICH IS THE TIME OF SUPPLY. That is when the rule
        says to issue, and it is why this sits here rather than being generated
        when somebody asks to download one — a document dated the day it was
        requested would be dated wrongly.

        ⚠️ SAME UNIT OF WORK AS THE STATUS CHANGE, on purpose. An order marked
        complete with no invoice, and an invoice for an order that rolled back,
        are both states worth making impossible; `invoicing.issue` adds and
        flushes but never commits, so the `commit` below owns both.

        ⚠️ A FAILURE HERE MUST NOT UN-COMPLETE THE ORDER. The food was
        delivered — that is a fact about the world, and refusing to record it
        because a document could not be numbered would be the tail wagging the
        dog. The order completes, the failure is logged loudly, and the
        document can be issued later.

        Returns without doing anything for an unregistered supplier, which is
        `issue`'s own decision to make; see `app/invoicing/service.py`.
        """
        if status is not OrderStatus.completed:
            return

        restaurant = await self._db.get(Restaurant, order.restaurant_id)
        if restaurant is None:  # pragma: no cover - FK guarantees it
            return
        try:
            await invoicing.issue(self._db, order, restaurant)
        except Exception:  # noqa: BLE001 — never fail a delivery for a document
            # ⚠️ COUNTED AS WELL AS LOGGED, AND THE COUNTER IS THE POINT.
            # Completing the order anyway is correct — the food was delivered —
            # which is exactly why this failure has no other symptom. Nothing
            # errors, the diner is served, and a tax document simply does not
            # exist until somebody goes looking months later.
            # `InvoiceIssueFailing` in `deploy/prometheus/alerts.yml` fires on
            # any increase over an hour.
            INVOICE_FAILURES.inc()
            log.exception(
                "could not issue an invoice for order %s; it completed anyway",
                order.code,
            )

    async def cancel(
        self,
        restaurant_id: int,
        code: str,
        *,
        by: CancelledBy = CancelledBy.diner,
        reason: str | None = None,
        only_from: "frozenset[OrderStatus] | None" = None,
    ) -> Order:
        """Cancel, attributing it. Defaults to the diner, because this is the
        path `OrderLifecycle` uses and a diner asking is the common case.

        `only_from` is the caller's own window, re-checked under a row lock —
        see `set_status`. The diner's path passes `DINER_CANCELLABLE_FROM`; the
        console and the sweeper pass nothing, because a restaurant may cancel
        from any state the lifecycle allows.
        """
        order = await self.set_status(
            restaurant_id, code, OrderStatus.cancelled, by=by, only_from=only_from
        )
        if reason and not order.cancellation_reason:
            order.cancellation_reason = reason
            await self._db.commit()
        return order

    async def get(self, restaurant_id: int, code: str) -> Order:
        return await self._owned(restaurant_id, code)

    async def _owned(
        self, restaurant_id: int, code: str, *, for_update: bool = False
    ) -> Order:
        """This restaurant's order, optionally locked for the rest of the
        transaction.

        ⚠️ `for_update` IS OFF BY DEFAULT ON PURPOSE. Almost every caller reads
        an order to show it to somebody, and a read that takes a row lock turns
        a busy orders board into a queue behind whichever tab is slowest. Only
        a caller about to decide something on the strength of the status it
        just read has any business holding it — see `set_status`'s `only_from`.

        `of=Order` because the eager load joins `order_items`: an unqualified
        FOR UPDATE would try to lock the joined rows too, which Postgres
        refuses on an outer join and which would be the wrong rows anyway.
        """
        stmt = (
            select(Order)
            .where(Order.code == code, Order.restaurant_id == restaurant_id)
            .options(selectinload(Order.items))
        )
        if for_update:
            stmt = stmt.with_for_update(of=Order)
        order = (await self._db.execute(stmt)).scalar_one_or_none()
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
