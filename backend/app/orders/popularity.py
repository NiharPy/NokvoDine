"""What people actually order here.

One definition of "most ordered", because there are two callers who must not
disagree: `GET /api/diner/popular` builds the WhatsApp list a diner taps, and
`ReplyComposer` puts the same ranking in the model's facts so the prose above
that list describes it rather than inventing a different order. Two queries
would eventually rank differently, and the diner would be looking at both.

WHAT THIS REPLACES. `agent.py` printed "Here's what people order most:" above a
list sorted by `MenuItem.popular`, and the composer tagged menu items
`[popular]` from the same column — a boolean a restaurant typed into
`menu.json`. It is a perfectly good thing for a kitchen to say about itself and
it was never evidence of what anyone ordered.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.menu import MenuItem
from app.models.order import COUNTED, Order, OrderItem
from app.models.restaurant import Restaurant

# Rows a diner can be shown at once. WhatsApp's list cap is 10 and
# `whatsapp_api.send_list` truncates past it SILENTLY, so a larger number here
# would produce a quietly shortened message rather than an error.
POPULAR_LIMIT = 10

# How far back "what people order" looks.
#
# All-time ossifies: a dish that sold well a year ago stays first forever and
# the list stops being news. Thirty days is what a diner means by the question.
POPULAR_WINDOW_DAYS = 30

# Distinct orders needed inside that window before it is evidence rather than a
# quiet week. Below this the ranking widens to all time — and the caller is
# told which, because the two support different sentences.
RECENT_ORDER_FLOOR = 5

# This runs on a reply path, so it is bounded like every other query that does
# (README §29). Exceeding it is not an error: the ranking is an enhancement and
# the reply is the product.
POPULAR_BUDGET_SECONDS = 3.0

Basis = Literal["recent", "all_time", "none"]


def _query(restaurant: Restaurant, limit: int, since: datetime | None):
    """Top dishes by quantity ordered, as live, orderable menu rows.

    GROUPED BY `menu_items.id`, NOT by `order_items.name` — the opposite of
    `app/api/analytics.py`, and the difference is the purpose. That endpoint is
    a historical revenue report and must still count a dish after the menu item
    was deleted, so it groups the denormalised snapshot. This produces a list a
    diner TAPS TO ORDER, so every row has to be a dish that still exists, is
    still sold, and carries today's price. `OrderItem.menu_item_id` is
    `ON DELETE SET NULL`, so the join drops delisted dishes for free.
    """
    clauses = [
        Order.restaurant_id == restaurant.id,
        # Everything a cancellation did not undo. `COUNTED` derives itself from
        # the enum precisely so a status added later cannot be forgotten here.
        Order.status.in_(COUNTED),
        MenuItem.available.is_(True),
    ]
    if since is not None:
        clauses.append(Order.created_at >= since)
    # DEMO ORDERS COUNT ONLY FOR A DEMO RESTAURANT. A test order placed against
    # a real business is noise in its rankings and must not shape what its
    # customers are shown. A demo listing's demo orders are the only orders it
    # has, and excluding them would mean this can never demonstrate itself on
    # the seeded data.
    if not restaurant.is_demo:
        clauses.append(Order.is_demo.is_(False))

    return (
        select(MenuItem)
        .join(OrderItem, OrderItem.menu_item_id == MenuItem.id)
        .join(Order, Order.id == OrderItem.order_id)
        .where(*clauses)
        .group_by(MenuItem.id)
        # By QUANTITY, not by how many orders mentioned it: three biryanis on
        # one bill is three biryanis sold.
        .order_by(func.sum(OrderItem.qty).desc(), MenuItem.name)
        .limit(limit)
    )


async def most_ordered(
    db: AsyncSession, restaurant: Restaurant, limit: int = 5
) -> tuple[Basis, list[MenuItem]]:
    """`(basis, items)` — the ranking, and what it is made of.

    `basis` exists so the WORDING can be chosen by the data. "Here's what
    people order most" and "our kitchen's picks" are different sentences and
    only one of them is ever true; returning the evidence alongside the list is
    what stops a caller claiming the wrong one.
    """
    since = datetime.now(UTC) - timedelta(days=POPULAR_WINDOW_DAYS)

    recent_orders = (
        await db.execute(
            select(func.count(Order.id)).where(
                Order.restaurant_id == restaurant.id,
                Order.status.in_(COUNTED),
                Order.created_at >= since,
            )
        )
    ).scalar_one()

    # The window is chosen BEFORE the ranking runs, from how much evidence
    # exists rather than from how many rows came back. A thin month that
    # happens to return five dishes is still a thin month.
    basis: Basis = "recent" if recent_orders >= RECENT_ORDER_FLOOR else "all_time"
    rows = (
        (await db.execute(_query(restaurant, limit, since if basis == "recent" else None)))
        .scalars()
        .all()
    )
    if not rows:
        # No history at all, or none of it survives the availability join.
        # Either way there is nothing to claim.
        return "none", []
    return basis, list(rows)
