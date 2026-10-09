"""Opening, joining and closing a sitting at a table.

README §190. A sitting is one group's visit: it opens when somebody scans the
table's sticker, it gathers members as more phones scan the same one, and staff
close it when the group leaves.

⚠️ **THE SITTING IS WHAT A CART BELONGS TO, NOT THE TABLE.** A table is
permanent and its code is printed; the bill has to start fresh for the next
group. `app/cart/service.py:get_cart` resolves a seated diner to the sitting's
cart, which is what makes one cart shared by several phones.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import delete, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.menu import inventory
from app.models.cart import Cart, CartStatus
from app.models.order import COUNTED, CancelledBy, Order, OrderStatus
from app.models.restaurant import Restaurant
from app.models.table import RestaurantTable, TableSitting, TableSittingMember
from app.orders import notify

log = logging.getLogger("nokvo.dine_in")

#: What a diner is told when their unpaid round dies with the table.
#:
#: ⚠️ **A STRING, NOT A `RejectionReason`, FOR `SWEPT_UNPAID`'S REASON.** That
#: enum is the kitchen refusing food — out of stock, too busy, closing — and
#: every value has diner-facing wording to match. Nobody rejected this round:
#: it was never paid for, so the kitchen never saw it. `app/orders/sla.py` makes
#: the same distinction in the same words for the same case.
CLOSED_UNPAID = "the table was closed before this was paid for"


class Unsettled(Exception):
    """Raised when a sitting with food on it is asked to close (§205).

    Carries the amount so the refusal can name it — "₹1,240 is unsettled" is
    an answer staff can act on and "cannot close" is not.
    """

    def __init__(self, owed_paise: int, rounds: int) -> None:
        self.owed_paise = owed_paise
        self.rounds = rounds
        super().__init__(
            f"{rounds} round(s) on this table are unsettled "
            f"({owed_paise / 100:.2f})"
        )


#: Statuses a round can hold while it is still OWED — `COUNTED`, exactly.
#:
#: ⚠️ **NOT A TUPLE WRITTEN OUT HERE, AND `app/models/order.py` SAYS WHY AT
#: LENGTH.** `COUNTED` is derived from the enum because the hand-written version
#: of it (`(new, completed)`) silently excluded `preparing` and
#: `out_for_delivery` from revenue for weeks after they were added — "a literal
#: tuple cannot notice a new state; a derivation cannot miss one. Any question
#: of the form 'did this order count?' asks here." Whether a table owes for a
#: round is that question with money on it.
#:
#: ⚠️ **AND IT EXCLUDES `pending_payment`, WHICH IS THE LEGACY SPLIT.** Before
#: §205 a dine-in round was born unpaid and invisible to the kitchen, and
#: `_cancel_unpaid_rounds` killed it when the table closed because nobody had
#: cooked it. Those rows can still exist. A round born AFTER §205 reaches the
#: kitchen immediately, so an unpaid one is food that was SERVED — never to be
#: cancelled and never to be swept. The two look identical in `paid_at` and mean
#: opposite things; `NOT_PLACED` is what tells them apart, and `COUNTED` already
#: honours it.
OWED = COUNTED


async def tab(db: AsyncSession, sitting_id: int) -> tuple[int, list[Order]]:
    """What this table owes, and the rounds behind it.

    ⚠️ **DERIVED, NEVER STORED — §190's RULE FOR THE ₹5 FEE, APPLIED TO THE
    WHOLE BILL.** That section refused to stamp the fee and derived it instead,
    because "a second writer is how two definitions drift apart". A running
    total on the sitting would be exactly that second writer: it would have to
    be incremented by every placement, decremented by every cancellation, and
    the day one path forgot, the table would be billed for food it did not eat
    or served food nobody charged for.

    ⚠️ **AND THE ₹5 IS ALREADY INSIDE THESE TOTALS.** `calculate_totals` stamps
    the sitting's fee onto the first round that clears `DINE_IN_FEE_FROM_PAISE`,
    and it is the RESTAURANT's cost — a diner eating in "is never charged a
    platform fee and never shown one". So this adds nothing to the sum; a bill
    that appended ₹5 would be charging the diner for something §190 says is not
    theirs.
    """
    rounds = list(
        (
            await db.execute(
                select(Order)
                .where(
                    Order.table_sitting_id == sitting_id,
                    Order.status.in_(OWED),
                    Order.paid_at.is_(None),
                )
                .order_by(Order.created_at, Order.id)
            )
        )
        .scalars()
        .all()
    )
    return sum(int(r.total_paise) for r in rounds), rounds


def label_for(diner_wa_id: str, display_name: str | None) -> str:
    """What to call one diner on a shared screen or a kitchen ticket.

    ⚠️ **SHORT, BECAUSE IT RIDES A FLOW'S LINE TEXT.** The cart screen has eight
    fixed slots and each line already carries a dish, a quantity and a price;
    "Chicken Biryani ×1 · Nihar" fits and "Chicken Biryani ×1 · Nihar Meelala"
    starts truncating on a narrow handset. So the first word of the profile name
    is what is used.

    ⚠️ **AND IT NEVER RETURNS NOTHING.** A diner with no profile name becomes
    the last four digits of their number, which is what a waiter can actually
    match against a phone on the table. An empty label would put a dangling
    separator on the ticket — the same failure `includes_phrase` was built to
    avoid.
    """
    first = (display_name or "").strip().split(" ")[0]
    return first if first else f"…{diner_wa_id[-4:]}"


async def open_at(
    db: AsyncSession,
    table: RestaurantTable,
    diner_wa_id: str,
    *,
    display_name: str | None = None,
) -> TableSitting:
    """Join the open sitting at this table, or open one, and seat this diner.

    ⚠️ **THE RACE IS HANDLED BY THE DATABASE, NOT BY LOOKING FIRST.** Two diners
    scanning one sticker within milliseconds both find no open sitting and both
    insert; `uq_open_sitting_per_table` makes one of them lose, and the loser
    re-reads and joins the winner's. The same argument
    `CartService.get_cart` makes for `uq_active_cart_per_diner`, and the reason
    both indexes are partial.
    """
    sitting = await _open_sitting(db, table.id)
    if sitting is None:
        sitting = TableSitting(
            restaurant_id=table.restaurant_id, table_id=table.id
        )
        savepoint = await db.begin_nested()
        db.add(sitting)
        try:
            await savepoint.commit()
        except IntegrityError:
            # Somebody else opened it between the read and the insert. Theirs is
            # as good as ours — this is why the index exists.
            await savepoint.rollback()
            sitting = await _open_sitting(db, table.id)
            assert sitting is not None  # the winner's row is committed
        else:
            log.info("opened sitting %s at table %s", sitting.id, table.code)

    await _seat(db, sitting, diner_wa_id, display_name)
    return sitting


async def _open_sitting(db: AsyncSession, table_id: int) -> TableSitting | None:
    return await db.scalar(
        select(TableSitting).where(
            TableSitting.table_id == table_id, TableSitting.closed_at.is_(None)
        )
    )


async def _seat(
    db: AsyncSession,
    sitting: TableSitting,
    diner_wa_id: str,
    display_name: str | None = None,
) -> None:
    """Record this diner at this sitting, leaving any other open one.

    ⚠️ **A DINER IS IN AT MOST ONE OPEN SITTING, AND THAT IS AN INVARIANT IN THE
    DATA RATHER THAN ONLY IN A QUERY.** Somebody who moves from table 4 to table
    7 mid-meal has their table-4 membership deleted, so "which cart is this
    diner's" has one answer everywhere rather than one answer per reader.

    ⚠️ **DELETED RATHER THAN MARKED WITH A `left_at`.** The honest alternative
    was a timestamp, and it was rejected twice over: it puts a second predicate
    on `seated_at`, which runs on every inbound message in the product, and it
    buys a history nothing reads — the lines they already added keep their own
    `added_by_wa_id`, so the old table's ticket is unaffected by their leaving.
    Membership of a CLOSED sitting is never deleted; that is the record of who
    was at a table.
    """
    held = await db.scalar(
        select(TableSittingMember).where(
            TableSittingMember.sitting_id == sitting.id,
            TableSittingMember.diner_wa_id == diner_wa_id,
        )
    )
    if held is not None:
        # Scanning the same sticker twice is one person sitting down, not two.
        # The name is refreshed, because a second scan is the cheapest chance to
        # learn one for somebody who had none the first time.
        if display_name and not held.display_name:
            held.display_name = display_name
            await db.commit()
        return

    elsewhere = (
        select(TableSittingMember.id)
        .join(TableSitting, TableSitting.id == TableSittingMember.sitting_id)
        .where(
            TableSittingMember.restaurant_id == sitting.restaurant_id,
            TableSittingMember.diner_wa_id == diner_wa_id,
            TableSitting.closed_at.is_(None),
        )
    )
    moved = (await db.execute(elsewhere)).scalars().all()
    if moved:
        await db.execute(
            delete(TableSittingMember).where(TableSittingMember.id.in_(moved))
        )
        log.info("diner moved to sitting %s", sitting.id)

    db.add(
        TableSittingMember(
            sitting_id=sitting.id,
            restaurant_id=sitting.restaurant_id,
            diner_wa_id=diner_wa_id,
            display_name=display_name,
        )
    )
    await db.commit()


async def labels(db: AsyncSession, sitting_id: int) -> dict[str, str]:
    """`{diner_wa_id: label}` for everyone at this sitting.

    One query, because a round of eight lines must not become eight lookups —
    and `place_order` needs the whole map at once to stamp every line.
    """
    rows = (
        await db.execute(
            select(TableSittingMember.diner_wa_id, TableSittingMember.display_name)
            .where(TableSittingMember.sitting_id == sitting_id)
            .order_by(TableSittingMember.joined_at, TableSittingMember.id)
        )
    ).all()
    return {wa_id: label_for(wa_id, name) for wa_id, name in rows}


async def seated_at(
    db: AsyncSession, restaurant_id: int, diner_wa_id: str
) -> int | None:
    """The open sitting this diner is part of, or None.

    ⚠️ **THE ONE DEFINITION OF "IS THIS DINER AT A TABLE", AND IT LIVES HERE
    RATHER THAN IN `CartService`.** `CartService.seated_at` delegates to it:
    that class asks the question on every cart operation, but the question is
    about dine-in and not about carts, and two copies of it would be two
    answers the day the closed-sitting predicate changes.

    ⚠️ **LOOKED UP FRESH EVERY TIME, NEVER CACHED.** A sitting can be closed by
    staff mid-conversation, and the next message must not keep writing to a cart
    nobody can check out.

    One indexed read on `(restaurant_id, diner_wa_id)` plus a primary-key join
    to check the sitting is still open — `ix_sitting_members_restaurant_diner`
    exists for exactly this, because it runs on every inbound message.
    """
    return await db.scalar(
        select(TableSittingMember.sitting_id)
        .join(TableSitting, TableSitting.id == TableSittingMember.sitting_id)
        .where(
            TableSittingMember.restaurant_id == restaurant_id,
            TableSittingMember.diner_wa_id == diner_wa_id,
            TableSitting.closed_at.is_(None),
        )
        # A diner cannot be at two open sittings — `_seat` leaves the old one
        # when they scan elsewhere — but ordering makes the answer
        # deterministic if one ever happens rather than picking whichever row
        # came back first.
        .order_by(TableSittingMember.joined_at.desc())
        .limit(1)
    )


async def labels_at(
    db: AsyncSession, restaurant_id: int, diner_wa_id: str
) -> dict[str, str] | None:
    """`{wa_id: label}` for this diner's table, or None if they are not seated.

    ⚠️ **ONE RESOLVER FOR EVERY SURFACE THAT RENDERS CART LINES**, because there
    are four of them — the WhatsApp cart summary, the static Flow's cart screen,
    v3's, and the endpoint's re-render — and a diner must not see names on some
    and not others. Returning None rather than an empty dict is what lets each
    renderer skip the work entirely for the delivery carts that are most of the
    product.
    """
    sitting = await seated_at(db, restaurant_id, diner_wa_id)
    return await labels(db, sitting) if sitting is not None else None


async def close(
    db: AsyncSession,
    sitting: TableSitting,
    restaurant: Restaurant,
    *,
    by_user_id: int | None = None,
) -> int:
    """Close a sitting. Returns how many unpaid rounds were cancelled.

    ⚠️ **AN UNPAID ROUND DIES NOW, NOT IN AN HOUR.** `place_order` reserves
    portions at placement, before any money arrives, and the SLA sweeper would
    otherwise hold them for the rest of the 60-minute payment window — on a dish
    with four portions left, that is real stock withheld from the next table for
    an order whose diners have gone home.

    ⚠️ **IDEMPOTENT, AND LOCKED, BECAUSE TWO STAFF WILL TAP IT.** The sitting row
    is taken `FOR UPDATE` and an already-closed sitting is a no-op — the same
    shape `set_status(only_from=…)` uses to serialise a diner's cancel against a
    kitchen's accept. Without it, two taps would both cancel and both notify,
    and the diner would hear twice about one round.

    `CancelledBy.restaurant`, because that is who ended it — and it means
    `refundable_paise` treats it as a full refund, which is correct and, for an
    unpaid round, moot: `notify._money_sentence` says "you haven't been charged"
    when `paid_at` is NULL.

    ⚠️ **AND SINCE §205 IT REFUSES A TABLE THAT STILL OWES FOR ITS FOOD.** The
    paragraph above was written when money arrived BEFORE the kitchen saw a
    round, which made "an unpaid round dies now" obviously right: nothing had
    been cooked. A running tab inverts it — an unpaid round is food that was
    cooked, carried out and eaten — so cancelling it would restore portions
    somebody has already finished and tell a diner they "haven't been charged"
    for a meal they just ate. `Unsettled` names the amount instead, and staff
    settle it or record a walk-out.
    """
    locked = await db.scalar(
        select(TableSitting)
        .where(TableSitting.id == sitting.id)
        .with_for_update(of=TableSitting)
    )
    if locked is None or locked.closed_at is not None:
        return 0

    # ⚠️ BEFORE ANYTHING IS CANCELLED OR ABANDONED, so a refusal leaves the
    # sitting exactly as it was. Checked inside the lock for the reason the
    # lock exists: two staff tapping Close must not both read "nothing owed".
    owed, rounds = await tab(db, locked.id)
    if rounds:
        raise Unsettled(owed, len(rounds))

    cancelled = await _cancel_unpaid_rounds(db, locked, restaurant)

    # The round still being built belongs to nobody now. `mark_abandoned`'s
    # reasoning, applied to a group leaving instead of one diner going quiet: a
    # cart left active on a closed sitting is a row nothing will ever check out.
    await db.execute(
        update(Cart)
        .where(
            Cart.table_sitting_id == locked.id, Cart.status == CartStatus.active
        )
        .values(status=CartStatus.abandoned)
        .execution_options(synchronize_session=False)
    )

    locked.closed_at = datetime.now(UTC)
    locked.closed_by_user_id = by_user_id
    await db.commit()
    log.info(
        "closed sitting %s (%s unpaid rounds cancelled)", locked.id, cancelled
    )
    return cancelled


async def _cancel_unpaid_rounds(
    db: AsyncSession, sitting: TableSitting, restaurant: Restaurant
) -> int:
    """Kill every round on this sitting that nobody paid for.

    Written as a conditional UPDATE rather than through `set_status`, which is
    `app/orders/sla.py:_expire_unpaid`'s choice for the identical situation and
    for its reason: the write has to arbitrate with a payment capture landing at
    the same moment. A late success is then recorded and refunded by
    `payments.apply_payment` rather than resurrected into a kitchen order.
    """
    from app.models.outbox import OutboxEvent
    from app.orders.events import order_cancelled

    rounds = (
        (
            await db.execute(
                select(Order)
                .where(
                    Order.table_sitting_id == sitting.id,
                    Order.status == OrderStatus.pending_payment,
                    Order.paid_at.is_(None),
                )
                .with_for_update(of=Order)
            )
        )
        .scalars()
        .all()
    )

    killed = 0
    for order in rounds:
        claimed = await db.execute(
            update(Order)
            .where(
                Order.id == order.id,
                Order.status == OrderStatus.pending_payment,
                Order.paid_at.is_(None),
            )
            .values(
                status=OrderStatus.cancelled,
                cancelled_by=CancelledBy.restaurant,
                cancellation_reason=CLOSED_UNPAID,
            )
            .execution_options(synchronize_session=False)
        )
        if not claimed.rowcount:
            continue
        await db.refresh(order)
        db.add(OutboxEvent(**order_cancelled(order)))
        message = notify.for_status_change(
            order, restaurant.name, restaurant.prep_time_minutes
        )
        if message is not None:
            db.add(message)
        # Held since placement by a table that has left. The kitchen never saw
        # this round, so nothing was cooked and every portion goes back.
        await inventory.restore_for_order(db, order.id)
        killed += 1

    return killed
