"""Support tickets, for the restaurant that has to answer them.

Tenant-scoped throughout: a ticket belongs to one restaurant and is only ever
reachable by that restaurant. `RestaurantId` is the whole check, and a ticket
from another tenant is a 404 rather than a 403 — the rule the rest of the
tenant-scoped routes follow, so the endpoint is not an oracle for what exists.

⚠️ ANSWERING A TICKET IS WHAT LIFTS THE RANKING PENALTY. `app/api/discovery.py`
counts open tickets older than the SLA on every search, so these routes are the
only way a restaurant gets its visibility back. That makes them worth being
explicit about: the reply reaches the diner's WhatsApp, and closing without a
reply is a real and separate outcome for a problem dealt with by phone.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import selectinload
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.tenancy import CurrentUser, RestaurantId
from app.models.order import Order
from app.models.support import SupportTicket, TicketStatus
from app.schemas.support import RespondIn, TicketOut, TicketSummary
from app.support import service as support

log = logging.getLogger("nokvo.api.support")

router = APIRouter(prefix="/api/support", tags=["support"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


def _out(ticket: SupportTicket) -> TicketOut:
    """The ticket, as the console sees it.

    ⚠️ READS `ticket.order` AND THEREFORE REQUIRES IT EAGERLY LOADED. Every
    caller goes through `_owned` or a query carrying `selectinload`; the guard
    below turns a future caller that forgets into a missing order code rather
    than a `MissingGreenlet` raised inside the response encoder.
    """
    from sqlalchemy import inspect

    order = None if "order" in inspect(ticket).unloaded else ticket.order
    return TicketOut(
        id=ticket.id,
        order_code=order.code if order else "",
        diner_wa_id=ticket.diner_wa_id,
        diner_name=order.diner_name if order else None,
        body=ticket.body,
        status=ticket.status,
        overdue=ticket.overdue(),
        response=ticket.response,
        responded_by=ticket.responded_by,
        answered_at=ticket.answered_at,
        created_at=ticket.created_at,
    )


async def _owned(db: AsyncSession, ticket_id: int, rid: int) -> SupportTicket:
    ticket = (
        await db.execute(
            select(SupportTicket)
            .where(SupportTicket.id == ticket_id, SupportTicket.restaurant_id == rid)
            .options(selectinload(SupportTicket.order))
        )
    ).scalars().first()
    if ticket is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such ticket.")
    return ticket


@router.get("/tickets", response_model=list[TicketOut])
async def list_tickets(
    db: SessionDep,
    rid: RestaurantId,
    open_only: Annotated[bool, Query()] = False,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[TicketOut]:
    """This restaurant's tickets, oldest open first.

    ⚠️ OLDEST FIRST, NOT NEWEST. Everywhere else in this console newest-first is
    right, because the newest order is the one being cooked. Here the oldest
    open ticket is the one closest to costing them visibility — and the one
    somebody has been waiting on longest.
    """
    query = (
        select(SupportTicket)
        .where(SupportTicket.restaurant_id == rid)
        .options(selectinload(SupportTicket.order))
        .order_by(
            # Open before handled, then oldest first within each.
            (SupportTicket.status != TicketStatus.open),
            SupportTicket.created_at,
        )
        .limit(limit)
    )
    if open_only:
        query = query.where(SupportTicket.status == TicketStatus.open)

    return [_out(t) for t in (await db.execute(query)).scalars().all()]


@router.get("/summary", response_model=TicketSummary)
async def summary(db: SessionDep, rid: RestaurantId) -> TicketSummary:
    """The counts, and what being behind currently costs.

    The penalty is returned rather than left implicit: a restaurant that cannot
    see it cannot act on it, and a reputation signal nobody can see is just an
    unexplained drop in orders.
    """
    overdue = await support.overdue_count(db, rid)
    return TicketSummary(
        open=await support.open_count(db, rid),
        overdue=overdue,
        ranking_penalty=support.penalty_for(overdue),
    )


@router.post("/tickets/{ticket_id}/respond", response_model=TicketOut)
async def respond(
    ticket_id: int,
    body: RespondIn,
    db: SessionDep,
    rid: RestaurantId,
    user: CurrentUser,
) -> TicketOut:
    """Reply to the diner. This is what clears the ranking penalty.

    ⚠️ THE REPLY IS QUEUED, NOT SENT INLINE. It goes through the same
    notification queue every other outbound message uses, which means the
    24-hour window is checked before anything is attempted — a diner who
    complained two days ago and has not messaged since cannot be reached with
    free-form text, and `app/messaging/notifier.py` marks that `skipped_window`
    rather than failing the restaurant's reply.
    """
    ticket = await _owned(db, ticket_id, rid)

    try:
        support.answer(ticket, response=body.response, by=user.name)
    except support.SupportError as exc:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT, str(exc)
        ) from exc

    await _queue_reply(db, ticket)
    await db.commit()
    # ⚠️ RE-READ THROUGH `_owned`, NEVER `db.refresh`. A refresh expires the
    # eagerly-loaded `order`, and the next attribute access is then a lazy load
    # reached during Pydantic serialisation — which raises `MissingGreenlet`
    # from inside the response encoder, where the traceback names neither the
    # query nor the endpoint. `Order.delivery` carries the same warning, and
    # `app/api/orders.py` re-reads after a PATCH for the same reason.
    return _out(await _owned(db, ticket_id, rid))


@router.post("/tickets/{ticket_id}/close", response_model=TicketOut)
async def close(
    ticket_id: int, db: SessionDep, rid: RestaurantId, user: CurrentUser
) -> TicketOut:
    """Handled another way — a phone call, a refund, nothing needed.

    ⚠️ A REAL OUTCOME, NOT A SHORTCUT. Without it a restaurant that sorted
    something out by phone would have to invent a reply to clear the ticket,
    and that invented reply reaches a real diner.
    """
    ticket = await _owned(db, ticket_id, rid)
    support.close(ticket, by=user.name)
    await db.commit()
    return _out(await _owned(db, ticket_id, rid))


async def _queue_reply(db: AsyncSession, ticket: SupportTicket) -> None:
    """Put the restaurant's answer on the diner's phone.

    Written into the same `notifications` queue as every order update, in the
    caller's transaction, so a reply is durable exactly when the ticket says it
    was given.
    """
    from app.models.notification import Notification, NotificationKind

    order = ticket.order or await db.get(Order, ticket.order_id)
    code = order.code if order else ""

    db.add(
        Notification(
            # Keyed on the TICKET, not the order: a restaurant may answer more
            # than one ticket on one order, and an event key that collapsed
            # them would silently drop the second reply.
            event_key=f"support:{ticket.id}",
            diner_wa_id=ticket.diner_wa_id,
            restaurant_id=ticket.restaurant_id,
            order_code=code,
            kind=NotificationKind.support_reply,
            body=f"About order {code}:\n\n{ticket.response}",
        )
    )
