"""Deciding what a diner meant about an ORDER, as opposed to a cart.

`OrderService` owns the writes. This owns the question that comes first: which
order does "my order" refer to, may this diner cancel it, and what would "the
usual" actually contain. Separate for the same reason `CartPipeline` is separate
from `CartService` — one layer decides, the other executes, and mixing them puts
"did they mean it?" inside the code that performs the change.

THE RULE THAT MATTERS MOST HERE

**A cancellation request must never touch the cart.** `app/cart/intents.py` has
always refused to map `simple_cancellation_request` to a cart operation, and the
reasoning in its docstring is the reasoning for this module existing: conflating
them would let "cancel my order" silently empty a cart while the real order
stood. So when there is no order to cancel, the answer is "there is nothing to
cancel" — never a quietly emptied cart.

TWO DIFFERENT CANCELLATION RIGHTS

`OrderService._CANCELLABLE_FROM` is what the *system* permits: `new`,
`preparing` or `ready`, because a restaurant must be able to cancel an order it
cannot fulfil even after starting it — and food on the pass has still not left
the shop.

`DINER_CANCELLABLE_FROM` below is narrower — `new` only. Once the kitchen has
committed food, the diner cannot unilaterally cancel; the restaurant bears that
cost and gets to make the call. That was decided as a business rule on
2026-08-18, and the two sets are deliberately distinct rather than one shared
constant, because they answer different questions.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.menu import MenuItem
from app.models.order import IN_FLIGHT, STATUS_LABELS, Order, OrderStatus

log = logging.getLogger("nokvo.orders.lifecycle")

# What a DINER may cancel. Narrower than the service's set on purpose — see the
# module docstring.
DINER_CANCELLABLE_FROM: frozenset[OrderStatus] = frozenset({OrderStatus.new})

# How far back "my order" reaches. A `new` order from last month is abandoned
# data rather than a pending meal, and dredging it up in answer to "cancel my
# order" would be surprising. Generous enough to cover a late-night order asked
# about the next morning.
LOOKBACK_HOURS = 24

# How many orders "the usual" may consider. One: the most recent. Averaging a
# diner's history into a composite order nobody placed would be worse than
# repeating the last one.
REORDER_SOURCES = 1


class CancelDecision(str, enum.Enum):
    """What should happen, decided before anything is written."""

    nothing_to_cancel = "NOTHING_TO_CANCEL"
    needs_confirmation = "NEEDS_CONFIRMATION"
    # More than one candidate. Naming them is the only safe answer — guessing
    # which order someone meant is the order-level version of the ambiguous
    # referent problem the cart resolver already refuses to guess at.
    ambiguous = "AMBIGUOUS"
    # The kitchen has started. The bot does not cancel; the restaurant calls.
    too_late = "TOO_LATE"
    cancelled = "CANCELLED"


@dataclass
class CancelOutcome:
    decision: CancelDecision
    order: Order | None = None
    candidates: list[str] = field(default_factory=list)
    message: str = ""


@dataclass
class ReorderLine:
    menu_item_id: int
    name: str
    quantity: int
    spice: str | None = None


@dataclass
class ReorderOutcome:
    source_code: str | None = None
    lines: list[ReorderLine] = field(default_factory=list)
    # Named, never silently dropped. "Your usual, minus the Chicken 65 which is
    # off today" is a good answer; quietly shipping a smaller order is not.
    unavailable: list[str] = field(default_factory=list)

    @property
    def is_empty(self) -> bool:
        return not self.lines


class OrderLifecycle:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def _recent(
        self, restaurant_id: int, diner_wa_id: str, *, limit: int = 5
    ) -> list[Order]:
        """This diner's recent orders HERE. Tenant-scoped, like everything but
        the taste graph."""
        since = datetime.now(UTC) - timedelta(hours=LOOKBACK_HOURS)
        return list(
            (
                await self._db.execute(
                    select(Order)
                    .where(
                        Order.restaurant_id == restaurant_id,
                        Order.diner_wa_id == diner_wa_id,
                        Order.created_at >= since,
                    )
                    .order_by(Order.created_at.desc())
                    .limit(limit)
                    .options(selectinload(Order.items))
                )
            )
            .scalars()
            .all()
        )

    async def plan_cancellation(
        self,
        restaurant_id: int,
        diner_wa_id: str,
        *,
        confirmed: bool = False,
        code: str | None = None,
    ) -> CancelOutcome:
        """Decide what "cancel my order" should do. Writes nothing unless
        `confirmed`.

        Confirmation is required for the same reason `CART_CLEAR` requires it,
        only more so: a diner who notices a wrong cart can fix it, and a diner
        whose order was wrongly cancelled has lost their dinner.

        `code` answers the ambiguous case: the diner was shown their cancellable
        orders and tapped one. It narrows the candidates rather than bypassing
        the checks — a tapped code still has to be this diner's, at this
        restaurant, and still cancellable. A button is a convenience, not an
        authorisation.
        """
        recent = await self._recent(restaurant_id, diner_wa_id)
        if code is not None:
            recent = [o for o in recent if o.code == code]

        # THE MOST RECENT LIVE ORDER IS WHAT "MY ORDER" MEANS.
        #
        # This is checked before scanning for anything cancellable, and the
        # ordering is the whole point. An earlier version took the first
        # cancellable order it could find, which produced a genuinely bad
        # outcome in live testing: a diner whose current order was already
        # `preparing`, with an older `new` order still on file, said "cancel my
        # order please" — and the system cancelled the OLD one. It refused
        # nothing and reported success, for an order the diner was not thinking
        # about.
        #
        # Nobody means "the oldest thing you still have open". They mean the meal
        # they are waiting for. So if the newest live order cannot be cancelled,
        # that is the answer — not a search for one that can.
        live = [
            o
            for o in recent
            if o.status in IN_FLIGHT
        ]
        if live and live[0].status not in DINER_CANCELLABLE_FROM:
            order = live[0]
            return CancelOutcome(
                CancelDecision.too_late,
                order=order,
                # No "already" — the labels are written as present-tense states
                # ("being cooked now"), and "is already being cooked now" reads
                # like a machine. This is text a diner reads on their phone.
                message=(
                    f"Order {order.code} is {STATUS_LABELS[order.status]}, so I "
                    f"can't cancel it from here. I'll ask the restaurant to "
                    f"call you."
                ),
            )

        cancellable = [o for o in live if o.status in DINER_CANCELLABLE_FROM]
        if not cancellable:
            # Nothing live at all. Distinguished from "too late" above, because
            # telling someone with food in the oven that they have no order is
            # worse than either answer alone.
            return CancelOutcome(
                CancelDecision.nothing_to_cancel,
                message=(
                    "You don't have an order waiting to be cancelled. If you "
                    "meant your cart, tell me what to take out of it."
                ),
            )

        if len(cancellable) > 1:
            codes = [o.code for o in cancellable]
            return CancelOutcome(
                CancelDecision.ambiguous,
                candidates=codes,
                message=(
                    "You have more than one order that can still be cancelled: "
                    + ", ".join(codes)
                    + ". Which one?"
                ),
            )

        order = cancellable[0]
        if not confirmed:
            return CancelOutcome(
                CancelDecision.needs_confirmation,
                order=order,
                candidates=[order.code],
                message=(
                    f"Cancel order {order.code}? That's the whole order — "
                    f"nothing will be delivered."
                ),
            )

        # Confirmed. The write itself belongs to OrderService, which emits the
        # cancellation event in the same transaction.
        from app.orders.service import InvalidTransition, OrderService

        # ⚠️ THE WINDOW IS RE-CHECKED AT THE WRITE, NOT ONLY AT THE READ ABOVE.
        # `_recent` ran before the diner was asked to confirm, and a person
        # takes seconds to answer — which is long enough for the kitchen to
        # accept. Passing the window down means the decision is made against
        # the locked row rather than against what was true when we asked.
        try:
            cancelled = await OrderService(self._db).cancel(
                restaurant_id, order.code, only_from=DINER_CANCELLABLE_FROM
            )
        except InvalidTransition:
            # The kitchen won. Nothing was written, no refund was asked for,
            # and the diner gets the same answer they would have got a second
            # earlier — including the offer to have the restaurant call, which
            # is the only thing that can still help them.
            log.info("diner cancel lost the race on %s", order.code)
            return CancelOutcome(
                CancelDecision.too_late,
                order=order,
                message=(
                    f"The kitchen just started order {order.code}, so I can't "
                    f"cancel it from here. I'll ask the restaurant to call you."
                ),
            )
        log.info("diner cancelled %s", cancelled.code)
        return CancelOutcome(
            CancelDecision.cancelled,
            order=cancelled,
            message=f"Order {cancelled.code} is cancelled. Nothing will be delivered.",
        )

    async def plan_modification(
        self, restaurant_id: int, diner_wa_id: str
    ) -> CancelOutcome:
        """"Change my order" — for an order that has already been placed.

        Reuses `CancelOutcome` because the answer is always one of the same two
        shapes: there is a live order and we decline to edit it, or there is no
        live order at all.

        WE DO NOT MODIFY, AT ANY STATUS. Decided 2026-08-19.

        The tempting design is cancel-and-replace on a `new` order: cancel it,
        rebuild it as a cart with the change, ask for confirmation. It is
        rejected because it destroys a real order *first*. A diner who stops
        replying halfway — closes WhatsApp, loses signal, gets distracted — is
        left with no order and a cart, which is strictly worse than a phone
        call. The restaurant can already cancel from the console if they agree
        to the change.

        The far commoner case never reaches here: a message like "change the
        gulab jamun to 1" is a CART edit the classifier mislabelled, and
        `app/cart/reconcile.py` Rule E corrects it from cart state before the
        pipeline gets this far.
        """
        recent = await self._recent(restaurant_id, diner_wa_id)
        live = [
            o
            for o in recent
            if o.status in IN_FLIGHT
        ]
        if not live:
            return CancelOutcome(
                CancelDecision.nothing_to_cancel,
                message=(
                    "You don't have an order in progress to change. If you meant "
                    "your cart, tell me what to change and I'll do it."
                ),
            )

        order = live[0]
        return CancelOutcome(
            CancelDecision.too_late,
            order=order,
            message=(
                f"Order {order.code} is already placed, so I can't change it from "
                f"here. I'll ask the restaurant to call you — they can usually "
                f"sort it out if the kitchen hasn't gone too far."
            ),
        )

    async def plan_reorder(
        self, restaurant_id: int, diner_wa_id: str
    ) -> ReorderOutcome:
        """What "the usual" would put in the cart. Proposals only.

        Never places an order. It resolves to lines the diner then confirms, so
        placement stays the single existing path through
        `OrderService.place_order()` — the same discipline the cart layer applies
        to the model: propose here, execute there.
        """
        source = None
        for order in await self._recent(restaurant_id, diner_wa_id, limit=10):
            if order.status is not OrderStatus.cancelled:
                source = order
                break
        if source is None:
            return ReorderOutcome()

        outcome = ReorderOutcome(source_code=source.code)
        ids = [i.menu_item_id for i in source.items if i.menu_item_id]
        live = {
            item.id: item
            for item in (
                await self._db.execute(
                    select(MenuItem).where(
                        MenuItem.id.in_(ids),
                        MenuItem.restaurant_id == restaurant_id,
                    )
                )
            )
            .scalars()
            .all()
        }

        for line in source.items:
            item = live.get(line.menu_item_id) if line.menu_item_id else None
            # A deleted dish and an unavailable one are the same outcome for the
            # diner: it cannot be reordered, and they should be told which.
            if item is None or not item.available:
                outcome.unavailable.append(line.name)
                continue
            outcome.lines.append(
                ReorderLine(
                    menu_item_id=item.id,
                    name=item.name,
                    quantity=line.qty,
                    spice=line.spice,
                )
            )
        return outcome
