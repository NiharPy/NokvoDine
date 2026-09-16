"""What NOKVO owes each restaurant, while Cashfree is not doing the splitting.

⚠️ **THIS EXISTS BECAUSE EASY SPLIT IS NOT ENABLED ON THE PRODUCTION MERCHANT
ACCOUNT.** Cashfree refuses vendor creation with "Merchant not enabled with easy
splits", and activation is an account-manager conversation with no timeline. So
NOKVO collects the whole order total and owes the restaurant its share, and
somebody pays that by bank transfer.

⚠️ **THE DEBT IS `orders.split_at IS NULL`, AND THAT IS NOT A NEW IDEA.** The
column already means "the restaurant's share has been dealt with" — Cashfree
stamped it when Easy Split allocated the money. A human transfer stamps the same
column for the same reason, so there is ONE definition of settled whoever did
it, and nothing has to be unpicked the day Easy Split is switched on.

⚠️ **A REPORT NOBODY OPENS IS THE SAME AS NO REPORT.** This is a payable, not a
dashboard: an order that is paid, cooked and never transferred is invisible
unless somebody looks. That is the weakest part of the whole arrangement, and
the reason `owed_total_paise` belongs somewhere a person sees without asking.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import exists, func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import NOT_PLACED, Order, OrderStatus
from app.models.payout import PayoutItem
from app.models.restaurant import Restaurant

log = logging.getLogger("nokvo.orders.settlements")


def _owed(query):
    """The clauses that define an unpaid debt. One definition, three callers.

    ⚠️ **`accepted_at IS NOT NULL` IS THE LOAD-BEARING ONE.** A paid order the
    kitchen never accepted is not money the restaurant has earned — it is money
    on its way back to the diner, and the SLA sweeper will cancel and refund it.
    Paying a restaurant for an order they refused, or never looked at, is the
    mistake this arrangement makes easy and Easy Split made impossible.
    """
    return query.where(
        Order.paid_at.is_not(None),
        Order.split_at.is_(None),
        Order.refunded_at.is_(None),
        Order.accepted_at.is_not(None),
        Order.status != OrderStatus.cancelled,
        Order.status.not_in(tuple(NOT_PLACED)),
        Order.is_demo.is_(False),
        # ⚠️ **AND NOT ALREADY SPOKEN FOR BY A PAYOUT BATCH.** `split_at` is
        # stamped when a transfer SUCCEEDS, never when one is queued — a queued
        # batch that fails has to leave its orders owed. That correct choice
        # leaves a window where an order is both `split_at IS NULL` and already
        # counted in a batch somebody is about to release, and without this
        # clause every surface built on `_owed` would show it a second time:
        # the Settler tab would offer it, and the next build would queue it into
        # a second batch. `payout_items.live` is the one flag that says "spoken
        # for", and it is cleared when a batch fails.
        ~exists(
            select(PayoutItem.id).where(
                PayoutItem.order_id == Order.id,
                PayoutItem.live.is_(True),
            )
        ),
    )


#: What the restaurant earned on one order: everything except NOKVO's fee.
#:
#: ⚠️ THE SAME SUBTRACTION `payments.restaurant_share_paise` DOES, and it must
#: stay the same. If the report and the split ever disagree about what a share
#: is, one of them pays the wrong number — and the report is the one a human
#: acts on.
_SHARE = Order.total_paise - func.coalesce(Order.service_paise, 0)


async def owed_by_restaurant(db: AsyncSession) -> list[dict]:
    """Every restaurant NOKVO owes money to, and how much. Newest debt last."""
    rows = (
        await db.execute(
            _owed(
                select(
                    Order.restaurant_id,
                    Restaurant.name,
                    func.count(Order.id),
                    func.sum(_SHARE),
                    func.min(Order.paid_at),
                ).join(Restaurant, Restaurant.id == Order.restaurant_id)
            )
            .group_by(Order.restaurant_id, Restaurant.name)
            .order_by(func.min(Order.paid_at))
        )
    ).all()
    return [
        {
            "restaurant_id": restaurant_id,
            "restaurant_name": name,
            "orders": int(count or 0),
            "owed_paise": int(total or 0),
            "oldest_paid_at": oldest,
        }
        for restaurant_id, name, count, total, oldest in rows
    ]


async def owed_orders(db: AsyncSession, restaurant_id: int) -> list[Order]:
    """The individual orders behind one restaurant's balance.

    What a person checks against their own records before transferring money,
    and what the marking step below stamps.
    """
    return list(
        (
            await db.execute(
                _owed(select(Order).where(Order.restaurant_id == restaurant_id))
                .order_by(Order.paid_at)
            )
        )
        .scalars()
        .all()
    )


async def mark_settled(
    db: AsyncSession, restaurant_id: int, codes: list[str]
) -> dict:
    """Record that these orders were paid to the restaurant by bank transfer.

    ⚠️ **NAMED ORDERS, NEVER "EVERYTHING OWED".** A transfer covers the orders
    somebody actually looked at and totalled; settling by "whatever is
    outstanding right now" would silently absorb an order that was paid between
    the report being read and the button being pressed — money marked paid that
    nobody sent.

    ⚠️ AND IT ONLY EVER STAMPS ORDERS THAT ARE GENUINELY OWED. A code that has
    already been settled, refunded, or never accepted is skipped and reported
    back rather than stamped, so a double-paste cannot pay twice.
    """
    if not codes:
        return {"settled": 0, "settled_paise": 0, "skipped": []}

    wanted = set(codes)
    owed = {o.code: o for o in await owed_orders(db, restaurant_id)}

    now = datetime.now(UTC)
    settled, total = [], 0
    for code in wanted:
        order = owed.get(code)
        if order is None:
            continue
        order.split_at = now
        settled.append(code)
        total += int(order.total_paise) - int(order.service_paise or 0)

    await db.commit()
    skipped = sorted(wanted - set(settled))
    log.info(
        "settled %d order(s) worth %d paise to restaurant %s (skipped %s)",
        len(settled), total, restaurant_id, skipped or "none",
    )
    return {
        "settled": len(settled),
        "settled_paise": total,
        "skipped": skipped,
    }
