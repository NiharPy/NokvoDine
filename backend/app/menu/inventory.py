"""Portions: how many servings of a dish exist, and what happens when they run out.

A kitchen preps a number. Orders consume it. At zero the dish switches itself
off, and every path that already knows how to refuse an unavailable dish refuses
it — `app/chat/render.py:unavailable` says "sold out today", the admission gate
in `app/orders/admission.py` names it in a refusal, `app/catalog/product.py`
pushes `out of stock` to Meta. **Nothing in the conversation layer changed to
support this feature**, which is the measure of whether the design was right:
"sold out" was already a state the system handled well, and portions are a new
way of entering it rather than a new state.

⚠️ **THE ONE HARD PROBLEM IS THE LAST PORTION.** Two diners who tap "place
order" in the same second must not both get it. The read-modify-write that
suggests itself —

    item = await db.get(MenuItem, id)        # both read 1 remaining
    if item.portions_remaining >= qty:       # both pass
        item.portions_remaining -= qty       # both write 0

— oversells, and does so exactly when it hurts: a busy service. It is also the
version that passes every single-threaded test. So the decrement is **one
guarded UPDATE statement**:

    UPDATE menu_items SET portions_remaining = portions_remaining - :qty
     WHERE id = :id AND portions_remaining >= :qty

`rowcount` is the verdict. The database evaluates the test and the write as one
operation, so the loser of the race updates nothing and is told the truth. No
application lock is taken, no row is held for the length of a transaction, and
it compiles identically on Postgres and SQLite — so the offline suite exercises
the real statement rather than a mock of it. `ck_item_portions_non_negative`
backs it up: were a future caller ever to decrement some other way, the database
refuses rather than quietly going negative.

⚠️ **AND IT RUNS INSIDE THE ORDER'S OWN TRANSACTION.** That is what makes the
reservation honest in both directions. An order that fails after this point —
a code collision, a dropped connection — rolls the counter back with everything
else, because it was never a separate unit of work. `place_order`'s retry loop
re-runs this after its rollback and that is correct by construction rather than
by remembering to compensate.

⚠️ **NULL IS UNTRACKED AND IS LEFT ENTIRELY ALONE.** Every row that existed
before this feature is NULL, so a kitchen that does not count portions sells
exactly as it always did. The guard `portions_remaining IS NOT NULL` is on every
statement here; a missing one would silently start counting for everybody.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.inventory import SYSTEM_ACTOR, InventoryMovement, MovementReason
from app.models.menu import MenuItem

log = logging.getLogger("nokvo.menu.inventory")


@dataclass(frozen=True, slots=True)
class Shortfall:
    """A dish the kitchen cannot serve in the quantity asked for."""

    menu_item_id: int
    name: str
    wanted: int
    remaining: int


def _utcnow() -> datetime:
    return datetime.now(UTC)


async def reserve(
    db: AsyncSession,
    wanted: dict[int, int],
    *,
    order_id: int | None = None,
) -> list[Shortfall]:
    """Consume portions for an order. Returns what could not be served.

    `wanted` is `{menu_item_id: quantity}` — already summed per dish by the
    caller, because a cart may hold the same dish on two lines ("biryani mild"
    and "biryani hot" are different variants of one counter) and decrementing
    per line would let the pair oversell between them.

    ⚠️ **EITHER EVERY DISH IS RESERVED OR THE CALLER MUST ABANDON THE
    TRANSACTION.** A non-empty return means some dishes were already
    decremented, and this function does NOT put them back. That is not an
    oversight: the caller is `place_order`, the shortfall becomes a
    `NotAdmissible`, and the transaction rolls back — which undoes the partial
    reservation more completely and more cheaply than compensating statements
    could. Any future caller that wants to continue after a shortfall has to
    restore them itself, and should think hard about why it is not just
    rolling back.

    Writes no movement rows for a shortfall, for the same reason: the ledger
    describes what happened, and nothing happened.
    """
    if not wanted:
        return []

    items = {
        item.id: item
        for item in (
            await db.execute(
                select(MenuItem).where(MenuItem.id.in_(list(wanted)))
            )
        )
        .scalars()
        .all()
    }

    shortfalls: list[Shortfall] = []
    for item_id, quantity in wanted.items():
        item = items.get(item_id)
        # A missing item is not this module's problem to report. `place_order`
        # has already priced the line and the foreign key guarantees the row;
        # inventing a shortfall for it would turn a referential bug into a
        # confusing sentence about portions.
        if item is None or item.portions_remaining is None:
            continue

        result = await db.execute(
            update(MenuItem)
            .where(
                MenuItem.id == item_id,
                # ⚠️ RE-ASSERTED IN THE STATEMENT, not merely checked above.
                # The row was read a moment ago; between then and now another
                # transaction may have switched tracking off entirely, and this
                # must not resurrect a counter the kitchen abandoned.
                MenuItem.portions_remaining.is_not(None),
                MenuItem.portions_remaining >= quantity,
            )
            .values(portions_remaining=MenuItem.portions_remaining - quantity)
        )

        if result.rowcount == 0:
            # Lost the race, or never had enough. Re-read to say how many are
            # actually left rather than quoting the stale number — a diner told
            # "only 2 left" who then cannot order 2 is worse served than one
            # told the truth.
            remaining = (
                await db.execute(
                    select(MenuItem.portions_remaining).where(MenuItem.id == item_id)
                )
            ).scalar_one_or_none()
            shortfalls.append(
                Shortfall(
                    menu_item_id=item_id,
                    name=item.name,
                    wanted=quantity,
                    remaining=remaining or 0,
                )
            )
            continue

        # Re-read for the ledger's `balance_after`, and to decide whether this
        # was the sale that emptied the dish.
        #
        # ⚠️ READ FROM THE DATABASE RATHER THAN OFF `item`, DELIBERATELY —
        # though `item.portions_remaining` would in fact be correct here.
        # SQLAlchemy's default `synchronize_session="auto"` evaluates the
        # criteria above in Python and updates the identity map, so the session
        # object does track the decrement (verified, not assumed). But that is
        # a property of a strategy flag nobody here passed, and the decision
        # below — whether to take this dish off the menu — is too consequential
        # to rest on it. One SELECT per dish per order is a cheap price for a
        # value that cannot be wrong.
        balance = (
            await db.execute(
                select(MenuItem.portions_remaining).where(MenuItem.id == item_id)
            )
        ).scalar_one()

        db.add(
            InventoryMovement(
                restaurant_id=item.restaurant_id,
                menu_item_id=item_id,
                delta=-quantity,
                balance_after=balance,
                reason=MovementReason.sale,
                order_id=order_id,
            )
        )

        if balance == 0:
            await _switch_off(db, item_id)

    return shortfalls


async def restore(
    db: AsyncSession,
    wanted: dict[int, int],
    *,
    order_id: int | None = None,
) -> None:
    """Put portions back, because the food was never made.

    ⚠️ **CALLED ONLY WHEN AN ORDER DIED BEFORE THE KITCHEN ACCEPTED IT.** The
    line is `accepted_at IS NULL` — the same line the SLA sweeper uses to decide
    what it may touch, and for the same reason: once a restaurant has taken
    responsibility for an order, the rice is in the pan. Restoring a portion
    then would offer a diner food that does not exist, which is the phone call
    this whole feature exists to prevent. An order cancelled while cooking
    keeps its portions consumed, and that is a deliberate, conservative loss.

    Untracked dishes are skipped: a dish whose counter was switched off between
    the sale and the cancellation has no counter to credit, and inventing one
    from the refund would start tracking a dish nobody asked to track.
    """
    if not wanted:
        return

    items = {
        item.id: item
        for item in (
            await db.execute(select(MenuItem).where(MenuItem.id.in_(list(wanted))))
        )
        .scalars()
        .all()
    }

    for item_id, quantity in wanted.items():
        item = items.get(item_id)
        if item is None or item.portions_remaining is None:
            continue

        await db.execute(
            update(MenuItem)
            .where(
                MenuItem.id == item_id,
                MenuItem.portions_remaining.is_not(None),
            )
            .values(portions_remaining=MenuItem.portions_remaining + quantity)
        )
        balance = (
            await db.execute(
                select(MenuItem.portions_remaining).where(MenuItem.id == item_id)
            )
        ).scalar_one()

        db.add(
            InventoryMovement(
                restaurant_id=item.restaurant_id,
                menu_item_id=item_id,
                delta=quantity,
                balance_after=balance,
                reason=MovementReason.restock,
                order_id=order_id,
            )
        )
        await _switch_on_if_counter_closed_it(db, item_id)


async def restore_for_order(db: AsyncSession, order_id: int) -> None:
    """Give back everything one order took, by id.

    ⚠️ **THE SINGLE ENTRY POINT FOR "THIS ORDER DIED", AND THERE ARE THREE
    CALLERS BECAUSE THERE ARE THREE WAYS AN ORDER DIES.** A restaurant
    rejecting and a diner cancelling run through `OrderService.set_status`;
    the SLA sweeper and the unpaid-checkout expiry both bypass it on purpose
    (they stamp `cancelled_by` in the same write and hold row locks, so they
    cannot afford a second code path). A restore wired only into `set_status`
    would silently never fire for an order **nobody answered** — which is both
    the commonest way an order dies overnight and the case where the kitchen
    most needs its portions back before it opens.

    That is the same trap `SLASweeper._refund_cancelled` records for refunds,
    one layer down, and it is why this lives here rather than in `set_status`:
    one definition of what an order owes back, reachable from all three.

    Reads `order_items` directly rather than through `Order.items`, so a caller
    holding an order whose relationship was never eager-loaded does not trip a
    lazy load outside the async context — the sweeper selects `Order` without
    its items and would otherwise raise MissingGreenlet here rather than
    anywhere near the cause.

    ⚠️ A NULL `menu_item_id` IS SKIPPED. `order_items.menu_item_id` is ON
    DELETE SET NULL so history survives a deleted dish, which means an order
    can name a dish that no longer exists. The line keeps its frozen name and
    price; it simply has nothing to give back.
    """
    from app.models.order import OrderItem

    rows = (
        await db.execute(
            select(OrderItem.menu_item_id, OrderItem.qty).where(
                OrderItem.order_id == order_id,
                OrderItem.menu_item_id.is_not(None),
            )
        )
    ).all()

    # Summed per dish for the same reason `place_order` sums before reserving:
    # two lines can share one counter.
    wanted: dict[int, int] = {}
    for item_id, qty in rows:
        wanted[item_id] = wanted.get(item_id, 0) + qty

    await restore(db, wanted, order_id=order_id)


async def _switch_off(db: AsyncSession, item_id: int) -> None:
    """The counter hit zero: take the dish off the menu.

    ⚠️ **`sold_out_at` IS STAMPED IN THE SAME STATEMENT THAT CLEARS
    `available`**, because the pair is what tells a later reader who turned the
    dish off. See `MenuItem.sold_out_at`.
    """
    await db.execute(
        update(MenuItem)
        .where(MenuItem.id == item_id)
        .values(available=False, sold_out_at=_utcnow())
    )
    log.info("menu item %s sold out; switched off", item_id)


async def _switch_on_if_counter_closed_it(db: AsyncSession, item_id: int) -> None:
    """Put a dish back on the menu, but only if the counter is what took it off.

    ⚠️ **`sold_out_at IS NOT NULL` IS THE WHOLE GUARD, AND IT IS IN THE WHERE
    CLAUSE.** A dish an owner pulled by hand — a bad batch, a missing
    ingredient — has `available=False` and `sold_out_at` NULL, and a restored
    portion must not override that decision. Checking it in Python instead
    would be a race with the owner's own toggle.
    """
    result = await db.execute(
        update(MenuItem)
        .where(
            MenuItem.id == item_id,
            MenuItem.sold_out_at.is_not(None),
            MenuItem.portions_remaining > 0,
        )
        .values(available=True, sold_out_at=None)
    )
    if result.rowcount:
        log.info("menu item %s back in stock; switched on", item_id)


async def set_prep(
    db: AsyncSession,
    item: MenuItem,
    portions: int | None,
    *,
    actor: str = SYSTEM_ACTOR,
    note: str | None = None,
) -> None:
    """Declare what the kitchen made, or stop counting this dish.

    `portions=None` switches tracking off: the dish becomes unlimited again and
    its counter's remaining balance is recorded as an `untracked` movement, so
    the ledger still reconciles rather than ending on an unexplained drop.

    ⚠️ **AN ABSOLUTE NUMBER, NOT A DELTA, AND IT MAY MOVE THE COUNTER DOWN.**
    "I have 40" is the sentence a kitchen says in the morning, and it is a
    statement about the world rather than an adjustment to a previous one. When
    it lands on a dish that already had 12 the movement's delta is +28; when it
    lands on one that had 50 it is −10. A kitchen correcting itself should not
    have to do that arithmetic.

    ⚠️ **PREP SWITCHES THE DISH BACK ON, AND IT IS THE ONE PLACE THAT DOES SO
    UNCONDITIONALLY.** Declaring a prep is an explicit human act on this dish,
    so it overrides a manual pull as well as a sold-out one — a cook who pulled
    a bad batch and then prepped a good one has said everything needed. This is
    deliberately unlike `restock`, which is an automatic consequence and
    therefore may only undo the counter's own decision. A prep of 0 is the
    exception within the exception: it means "I have none", which switches the
    dish off rather than on.
    """
    previous = item.portions_remaining

    if portions is None:
        if previous is None:
            return  # already untracked; nothing happened, so nothing is logged
        item.portions_remaining = None
        item.portions_initial = None
        # ⚠️ CLEARED TOO, because a dish left with `sold_out_at` set and no
        # counter is a dish the next restock would switch back on for no
        # reason. Untracking is a return to the pre-feature state in full.
        item.sold_out_at = None
        item.available = True
        db.add(
            InventoryMovement(
                restaurant_id=item.restaurant_id,
                menu_item_id=item.id,
                delta=-previous,
                balance_after=None,
                reason=MovementReason.untracked,
                actor=actor,
                note=note,
            )
        )
        return

    item.portions_remaining = portions
    item.portions_initial = portions
    if portions == 0:
        item.available = False
        item.sold_out_at = _utcnow()
    else:
        item.available = True
        item.sold_out_at = None

    db.add(
        InventoryMovement(
            restaurant_id=item.restaurant_id,
            menu_item_id=item.id,
            delta=portions - (previous or 0),
            balance_after=portions,
            reason=MovementReason.prep,
            actor=actor,
            note=note,
        )
    )


async def adjust(
    db: AsyncSession,
    item: MenuItem,
    delta: int,
    reason: MovementReason,
    *,
    actor: str = SYSTEM_ACTOR,
    note: str | None = None,
) -> int:
    """Nudge a tracked counter: a top-up, some waste, a miscount. Returns the balance.

    ⚠️ **CLAMPED AT ZERO RATHER THAN REFUSED.** A cook filing "4 went in the
    bin" against a counter showing 3 has made a reporting error, not an attempt
    to oversell, and rejecting it leaves the dish on the menu with phantom
    portions — the worse of the two outcomes. The movement records the delta
    that was actually applied, so the ledger still sums to the counter.

    `portions_initial` is deliberately untouched. "12 of 40 left" after a +10
    would be a lie about one number or the other; the ledger is where a top-up
    is visible.
    """
    if item.portions_remaining is None:
        raise UntrackedItem(
            f"{item.name} does not have portions set, so there is nothing to "
            f"adjust. Set today's prep first."
        )

    applied = max(delta, -item.portions_remaining)
    balance = item.portions_remaining + applied
    item.portions_remaining = balance

    if balance == 0:
        item.available = False
        item.sold_out_at = _utcnow()
    elif item.sold_out_at is not None:
        # The counter closed this dish and a top-up has reopened it. Same rule
        # as `_switch_on_if_counter_closed_it`: only the counter's own decision
        # is undone, never an owner's manual pull.
        item.available = True
        item.sold_out_at = None

    db.add(
        InventoryMovement(
            restaurant_id=item.restaurant_id,
            menu_item_id=item.id,
            delta=applied,
            balance_after=balance,
            reason=reason,
            actor=actor,
            note=note,
        )
    )
    return balance


class UntrackedItem(Exception):
    """An adjustment was filed against a dish nobody is counting.

    Its own exception rather than a bare `ValueError` so the route can map it
    to a 409 with its sentence intact — "set today's prep first" is the action,
    and a 500 would hide it.
    """
