"""The diner's view of their own order, behind a link.

WHAT THIS IS FOR. A diner who has ordered has one question for the next forty
minutes, and WhatsApp is a poor place to answer it repeatedly: "where is it".
`app/chat/tracking_flow.py` puts the answer in a Flow they already have open,
and this is what that Flow's "Track your rider" button opens — because a Flow
has no map component and a map is the honest answer to that question.

⚠️ SAME TOKEN DISCIPLINE AS A RIDER'S LINK, AND FOR A STRONGER REASON. This one
shows somebody's home address and, while a delivery is live, a named person's
position. It is minted at send time, stored only as an HMAC, and cannot be
recovered — see `app/self_delivery/tokens.py`.

⚠️ IT IS MINTED ON ACCEPTANCE, NOT ON `ready`, WHICH IS WHY IT LIVES ON THE
ORDER AND NOT ON THE RUN. The diner is told the kitchen has started minutes
after they order; a run may not exist for another twenty minutes, and on an
order with no rider it never exists at all.
"""

from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.geo import distance_km
from app.models.order import Order, OrderStatus
from app.models.self_delivery import LIVE_RUN, DeliveryRun, OrderFeedback
from app.self_delivery import runs, tokens


class TrackingNotFound(Exception):
    """Bad token, or an order whose link was never minted."""


def mint_link(order: Order) -> str:
    """A fresh tracking token for this order. Returns the plaintext ONCE.

    Rotates on every call, exactly as a rider's link does. The diner is sent
    this in one message, and a second send is a replacement rather than a
    duplicate — an order with two live tracking links is two things to revoke.
    """
    token = tokens.mint()
    order.tracking_token_hash = tokens.fingerprint(token)
    return token


def link_for(token: str) -> str:
    """The URL the diner opens. Same origin as the rider's — see `runs.link_for`."""
    from app.core.config import settings

    return f"{settings.public_base_url.rstrip('/')}/t/{token}"


async def resolve(db: AsyncSession, token: str) -> Order:
    """The order this link opens, or `TrackingNotFound`.

    ⚠️ NO EXPIRY, DELIBERATELY, AND IT IS THE ONE PLACE THIS DIFFERS FROM A
    RIDER'S LINK. A rider's link is a key to change something and is useless an
    hour later; this one is a receipt. A diner opening it next week to check
    what they ordered, or to leave feedback they did not get to at the door, is
    the thing working rather than a hole in it. What bounds the disclosure is
    that the live position stops being served the moment the trip ends —
    `position_of` below — so an old link shows an old order, never a person.
    """
    if not token:
        raise TrackingNotFound("No such order.")

    order = (
        await db.execute(
            select(Order).where(
                Order.tracking_token_hash == tokens.fingerprint(token)
            )
        )
    ).scalars().first()

    if order is None:
        raise TrackingNotFound("No such order.")
    return order


async def live_run(db: AsyncSession, order_id: int) -> DeliveryRun | None:
    return (
        await db.execute(
            select(DeliveryRun).where(
                DeliveryRun.order_id == order_id,
                DeliveryRun.status.in_(LIVE_RUN),
            )
        )
    ).scalars().first()


async def position_of(
    db: AsyncSession, run: DeliveryRun | None
) -> tuple[float, float] | None:
    """Where the rider is, IF the trip is live.

    ⚠️ THE GATE IS `started`, NOT "a ping exists". This is a named worker's
    location being shown to a customer, and the boundary a rider agreed to is
    the trip: from the moment they tap Start to the moment they tap Delivered.
    Serving the last known position after that would keep showing where somebody
    was long after they stopped delivering — most likely their next stop, or
    home.
    """
    if run is None or not run.live() or run.started_at is None:
        return None
    ping = await runs.last_ping(db, run.id)
    return (ping.lat, ping.lng) if ping else None


def distance_to_door(
    order: Order, position: tuple[float, float] | None
) -> float | None:
    """How far the rider still has to go, in km, or None.

    Straight-line, and the API says so rather than dressing it up as an ETA. A
    road distance needs a routing call per poll, and the number a diner is
    actually using this for — "is it close" — is answered by either.
    """
    if position is None or order.delivery_lat is None or order.delivery_lng is None:
        return None
    return round(
        distance_km(
            position[0], position[1], order.delivery_lat, order.delivery_lng
        ),
        1,
    )


def can_review(order: Order) -> bool:
    """Whether the feedback form should be open.

    Only once the food has arrived. A rating collected while an order is still
    being cooked is a rating of the wait, and the restaurant cannot tell the
    difference afterwards.
    """
    return order.status is OrderStatus.completed


async def feedback_for(db: AsyncSession, order_id: int) -> OrderFeedback | None:
    return (
        await db.execute(
            select(OrderFeedback).where(OrderFeedback.order_id == order_id)
        )
    ).scalars().first()


async def leave_feedback(
    db: AsyncSession, order: Order, *, rating: int, comment: str | None
) -> OrderFeedback:
    """Record what the diner said. A second submission CORRECTS the first.

    ⚠️ NOT AN ERROR, AND NOT A SECOND ROW. The Flow can be reopened from
    WhatsApp for as long as the message exists, so somebody changing their mind
    is ordinary. `uq` on `order_id` makes two rows impossible; this makes the
    second submission mean something sensible instead of a 409 the diner cannot
    act on.
    """
    existing = await feedback_for(db, order.id)
    if existing is not None:
        existing.rating = rating
        existing.comment = comment
        await db.commit()
        return existing

    record = OrderFeedback(
        order_id=order.id,
        restaurant_id=order.restaurant_id,
        rating=rating,
        comment=comment,
    )
    db.add(record)
    await db.commit()
    return record
