"""Look at the queued payout batches, and throw them away if you mean to.

    scripts/with-db.sh nokvo_prod .venv/bin/python -m app.payouts.batches report
    scripts/with-db.sh nokvo_prod .venv/bin/python -m app.payouts.batches cancel

⚠️ **WHY THIS EXISTS.** `PayoutBuilder` runs every 900 seconds on every
deployment and gates on nothing but bank details — README §140 chose that
deliberately, so "the report never goes dark" on a droplet with no Payouts
credentials. On a deployment that is not using Cashfree Payouts at all, nobody
ever releases what it builds, and those batches accumulate forever.

They no longer HIDE anything: `settlements._owed` now excludes only batches whose
claim is binding, so a queued proposal leaves the payable on the Settler ledger
where a person can settle it by hand. What is left is clutter with a Release
button next to it, and `report` is how you see how much of it there is.

⚠️ **`report` IS READ-ONLY AND IS THE DEFAULT.** A tool that changes money-adjacent
rows the moment you run it to find out what it would do is the shape of mistake
`with-db.sh` already wraps a production prompt around. Two verbs, and the
destructive one has to be typed.

⚠️ **AND `cancel` REFUSES A BATCH ANYBODY EVER TRIED TO SEND.** A queued batch
carrying a `last_error` is `release()`'s "most dangerous case": the call never
landed and the transfer may yet be in flight. Cancelling it would free its orders
to be paid a second time. Those are listed and skipped, never touched — see
`payout.claim_is_binding`.
"""

from __future__ import annotations

import asyncio
import sys

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import SessionLocal
from app.core.money import rupees
from app.models.order import Order
from app.models.payout import (
    Payout,
    PayoutItem,
    PayoutStatus,
    claim_is_binding,
)
from app.models.restaurant import Restaurant


async def _queued(db: AsyncSession) -> list[Payout]:
    return list(
        (
            await db.execute(
                select(Payout)
                .where(Payout.status == PayoutStatus.queued)
                .order_by(Payout.id)
            )
        )
        .scalars()
        .all()
    )


async def _codes(db: AsyncSession, payout: Payout) -> list[str]:
    """The order codes one batch is holding. What a person reconciles against."""
    return list(
        (
            await db.execute(
                select(Order.code)
                .join(PayoutItem, PayoutItem.order_id == Order.id)
                .where(PayoutItem.payout_id == payout.id)
                .order_by(Order.code)
            )
        )
        .scalars()
        .all()
    )


async def _binding(db: AsyncSession) -> set[int]:
    """Queued batches that must not be cancelled, by id."""
    return set(
        (
            await db.execute(
                select(Payout.id).where(
                    Payout.status == PayoutStatus.queued, claim_is_binding()
                )
            )
        )
        .scalars()
        .all()
    )


async def report(db: AsyncSession) -> int:
    """What is queued, for whom, and which orders it holds. Changes nothing."""
    batches = await _queued(db)
    if not batches:
        print("No queued payout batches.")
        return 0

    protected = await _binding(db)
    total = 0

    print(f"{len(batches)} queued payout batch(es):\n")
    for payout in batches:
        restaurant = await db.get(Restaurant, payout.restaurant_id)
        name = restaurant.name if restaurant else f"restaurant {payout.restaurant_id}"
        codes = await _codes(db, payout)
        total += int(payout.amount_paise)

        flag = ""
        if payout.id in protected:
            # ⚠️ NAMED IN THE REPORT, NOT DISCOVERED DURING THE CANCEL. This is
            # the one row on the page that somebody has to think about.
            flag = "  ⚠️ RELEASE ATTEMPTED — may be in flight, will NOT be cancelled"

        print(f"  #{payout.id}  {name}")
        print(
            f"      {payout.order_count} order(s)  {rupees(payout.amount_paise)}"
            f"  queued {payout.created_at:%Y-%m-%d %H:%M}{flag}"
        )
        print(f"      {', '.join(codes) or '(no items)'}")
        if payout.last_error:
            print(f"      last error: {payout.last_error}")
        print()

    print(f"total queued: {rupees(total)}")
    print(
        "\nThese do not hide anything from the Settler ledger — its orders are "
        "still\nsettleable by hand, and doing so cancels the batch that held "
        "them. Run\n`cancel` to clear them out anyway."
    )
    return 0


async def cancel(db: AsyncSession) -> int:
    """Void every queued batch that nobody has tried to send.

    ⚠️ **`cancelled`, AND `live` CLEARED — NOT A DELETE.** The row is the answer
    to "what was proposed and why is it not there any more", which is the first
    question anybody asks about a batch that vanished. `PayoutItem` documents the
    same choice for a failure: deleting items would enforce the rule and lose the
    evidence.
    """
    batches = await _queued(db)
    if not batches:
        print("No queued payout batches. Nothing to do.")
        return 0

    protected = await _binding(db)
    cancelled = freed = 0

    for payout in batches:
        if payout.id in protected:
            print(
                f"SKIPPED #{payout.id}: a release was attempted and may be in "
                f"flight. Confirm at Cashfree before touching it."
            )
            continue
        payout.status = PayoutStatus.cancelled
        for item in payout.items:
            item.live = False
            freed += 1
        cancelled += 1
        print(f"cancelled #{payout.id} ({payout.order_count} order(s))")

    await db.commit()
    print(
        f"\n{cancelled} batch(es) cancelled, {freed} order(s) released back to "
        f"the ledger."
    )
    if protected:
        print(
            f"{len(protected)} left alone. They are the only ones that could "
            f"cost a double payment."
        )
    return 0


async def main(argv: list[str]) -> int:
    command = argv[0] if argv else "report"
    if command in ("-h", "--help"):
        print(__doc__)
        return 0

    async with SessionLocal() as db:
        if command == "report":
            return await report(db)
        if command == "cancel":
            return await cancel(db)

    print(__doc__, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
