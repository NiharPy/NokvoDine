"""Tickets: opening, answering, and what being late costs.

⚠️ NOTHING HERE COMMITS EXCEPT THE ROUTES' OWN CALLERS. `open_ticket` runs
inside the webhook's transaction beside the Flow submission it came from, for
`app/wallet/service.py`'s reason: a ticket committed apart from the message
that raised it is a ticket that can exist without its cause, or the reverse.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import Order, OrderStatus
from app.models.support import (
    CANCELLED_COMPLAINT_HOURS,
    COMPLAINT_WINDOW_HOURS,
    HANDLED,
    MAX_PENALTY,
    PENALTY_STEP,
    SupportTicket,
    TicketStatus,
    overdue_before,
)

log = logging.getLogger("nokvo.support")

#: The longest issue we will store. Long enough for somebody to explain what
#: happened, short enough that the column is not a place to paste a novel —
#: WhatsApp's own text body caps well below this anyway.
MAX_BODY = 2_000


def _now() -> datetime:
    return datetime.now(UTC)


class SupportError(Exception):
    """Something a caller has to be told."""


class WindowClosed(SupportError):
    """Too long after the order finished to raise a new complaint."""


def complaints_close_at(order: Order) -> datetime | None:
    """When this order stops accepting new complaints, or None while it is live.

    ⚠️ THE WINDOW OPENS WHEN THE TRACKER FLOW ARRIVES AND CLOSES HERE. It is a
    deadline, not an opening: an order still being cooked, still on a bike, or
    an hour late has no deadline at all, because those are the orders most
    worth complaining about. §57 gates the RATING on delivery for the opposite
    reason — a rating collected mid-cook rates the wait — and the two rules
    point in different directions on purpose.
    """
    if order.status is OrderStatus.completed:
        # An order marked completed with no timestamp predates that column.
        # Falling back to placement is the conservative reading: it closes the
        # window rather than leaving it open forever on a data gap.
        finished = order.completed_at or order.created_at
        return _aware(finished) + timedelta(hours=COMPLAINT_WINDOW_HOURS)

    if order.status is OrderStatus.cancelled:
        return _aware(order.created_at) + timedelta(
            hours=CANCELLED_COMPLAINT_HOURS
        )

    # Still live. No deadline yet, and that is the whole point.
    return None


def can_complain(order: Order, *, now: datetime | None = None) -> bool:
    closes = complaints_close_at(order)
    return closes is None or (now or _now()) < closes


def _aware(value: datetime) -> datetime:
    """Postgres returns aware datetimes, SQLite naive ones, and comparing the
    two raises `TypeError`. The guard `CourierAccount.circuit_open` learned the
    hard way and every timestamp comparison since has carried."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


async def open_ticket(
    db: AsyncSession, order: Order, *, body: str
) -> SupportTicket | None:
    """Record a diner's problem. In the CALLER'S transaction.

    Returns None for an empty issue rather than raising: the Flow's text area
    is optional at the protocol level, and a diner who opened the support
    screen and submitted nothing has not reported anything. That is not an
    error to surface on their phone.

    ⚠️ NOT DEDUPLICATED, DELIBERATELY. A diner who writes twice has said two
    things — possibly the same thing more urgently — and collapsing them would
    hide the second. What IS bounded is the ranking penalty, which steps rather
    than growing per ticket, so a frustrated diner cannot drive a restaurant
    down by repeating themselves.
    """
    cleaned = (body or "").strip()[:MAX_BODY]
    if not cleaned:
        return None

    # ⚠️ REFUSED RATHER THAN SILENTLY DROPPED. A diner who typed a paragraph
    # about their dinner has to be told it did not go anywhere — the Flow is
    # static and baked at send time, so it cannot hide the support screen once
    # the window shuts, and the only place this can be said is here.
    if not can_complain(order):
        raise WindowClosed(
            f"order {order.code} is past its support window"
        )

    ticket = SupportTicket(
        restaurant_id=order.restaurant_id,
        order_id=order.id,
        diner_wa_id=order.diner_wa_id,
        body=cleaned,
        status=TicketStatus.open,
    )
    db.add(ticket)
    await db.flush()
    log.info(
        "support ticket %s opened for order %s", ticket.id, order.code
    )
    return ticket


def answer(ticket: SupportTicket, *, response: str, by: str | None = None) -> None:
    """The restaurant replying.

    ⚠️ `answered_at` IS SET ONCE. Response time is measured to the FIRST answer,
    so a second reply on a long thread must not reset the clock and quietly
    erase how long the diner originally waited.
    """
    cleaned = (response or "").strip()
    if not cleaned:
        raise SupportError("a reply needs something in it")

    ticket.response = cleaned[:MAX_BODY]
    ticket.responded_by = by
    ticket.status = TicketStatus.answered
    if ticket.answered_at is None:
        ticket.answered_at = _now()


def close(ticket: SupportTicket, *, by: str | None = None) -> None:
    """Handled some other way — a phone call, a refund, nothing needed.

    Stamps `answered_at` too, because for the purpose of the penalty this IS
    handling it: the question the ranking asks is "did anybody deal with this",
    not "did they type something back". A restaurant forced to invent a reply
    in order to clear a ticket would send that reply to a real diner.
    """
    ticket.status = TicketStatus.closed
    ticket.responded_by = ticket.responded_by or by
    if ticket.answered_at is None:
        ticket.answered_at = _now()


async def open_count(db: AsyncSession, restaurant_id: int) -> int:
    return int(
        (
            await db.execute(
                select(func.count())
                .select_from(SupportTicket)
                .where(
                    SupportTicket.restaurant_id == restaurant_id,
                    SupportTicket.status == TicketStatus.open,
                )
            )
        ).scalar_one()
    )


async def overdue_count(
    db: AsyncSession, restaurant_id: int, *, now: datetime | None = None
) -> int:
    return int(
        (
            await db.execute(
                select(func.count())
                .select_from(SupportTicket)
                .where(
                    SupportTicket.restaurant_id == restaurant_id,
                    SupportTicket.status == TicketStatus.open,
                    SupportTicket.created_at < overdue_before(now=now),
                )
            )
        ).scalar_one()
    )


def penalty_for(overdue: int) -> int:
    """How far a restaurant drops for being behind on support.

    ⚠️ BOUNDED AT `MAX_PENALTY`, AND THAT IS THE WHOLE DESIGN. The worst score
    sorts a kitchen below equivalent ones and NEVER removes it — a penalty that
    grew without limit would eventually be indistinguishable from delisting,
    and neither the restaurant nor a diner could tell "ranked down" from
    "closed".

    Reversible the moment a ticket is answered, because it is computed from
    live rows rather than accumulated into a stored score. There is nothing to
    forgive and nothing to decay.
    """
    if overdue <= 0:
        return 0
    return min(MAX_PENALTY, 1 + (overdue >= PENALTY_STEP))


async def penalties_for(
    db: AsyncSession,
    restaurant_ids: list[int],
    *,
    now: datetime | None = None,
) -> dict[int, int]:
    """The penalty for each of these restaurants, in ONE query.

    ⚠️ THIS RUNS ON EVERY DISCOVERY SEARCH, which is the busiest read path in
    the product and the only one with no login in front of it. It is a single
    grouped count over `ix_support_open_by_restaurant`, bounded by the
    candidate set the search already pulled — not a lookup per restaurant.
    A reputation signal that made search slow would be removed within a week
    and the incentive would go with it.

    Restaurants with nothing overdue are absent from the result rather than
    present as zero; every caller reads it with `.get(id, 0)`, which is also
    the honest default for a restaurant that has never had a ticket.
    """
    if not restaurant_ids:
        return {}

    rows = (
        await db.execute(
            select(SupportTicket.restaurant_id, func.count())
            .where(
                SupportTicket.restaurant_id.in_(restaurant_ids),
                SupportTicket.status == TicketStatus.open,
                SupportTicket.created_at < overdue_before(now=now),
            )
            .group_by(SupportTicket.restaurant_id)
        )
    ).all()

    return {int(rid): penalty_for(int(count)) for rid, count in rows}
