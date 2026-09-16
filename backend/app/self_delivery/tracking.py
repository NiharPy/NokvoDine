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
from app.models.delivery import LIVE, CourierProvider, Delivery, DeliveryStatus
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


# ------------------------------------------------------- somebody else's rider
#
# ⚠️ `live_run` ANSWERS "WHO IS CARRYING THIS" FOR THE RESTAURANT'S OWN RIDER
# AND CANNOT ANSWER IT FOR A COURIER, because a Pidge or Uber order writes a
# `deliveries` row and never a `DeliveryRun`. Every diner-facing surface asked
# only `live_run`, so an aggregator delivery showed no rider anywhere — under a
# button that says "Track your rider" — while the row beside it already held the
# courier's name and the provider's own tracking link, refreshed by
# `dispatcher._recheck` on every poll whether or not the status moved.
#
# ⚠️ AND NO COORDINATES, DELIBERATELY: WE HAVE NONE. Nothing stores a courier's
# position (Uber sends one and `app/api/delivery.py` drops it; Pidge's measured
# API has no location endpoint at all), so the provider's page is the only live
# answer that exists and this hands the diner a link to it rather than inventing
# a marker for our own map.


#: A courier delivery only has a PERSON on it once one is assigned. Before that
#: the row is a dispatch nobody has picked up, and "Ramesh is on the way" about
#: it would be a lie with a name in it.
NAMED: tuple[DeliveryStatus, ...] = (
    DeliveryStatus.assigned,
    DeliveryStatus.picked_up,
)

#: What a diner is told a provider is called. ⚠️ THE ENUM VALUE IS WIRE FORMAT,
#: the same rule `TrackOut.status_label` states for order status: `uber_direct`
#: on a phone is a database column, not a company.
COURIER_LABELS: dict[CourierProvider, str] = {
    CourierProvider.pidge: "Pidge",
    CourierProvider.uber_direct: "Uber",
    CourierProvider.shadowfax: "Shadowfax",
    CourierProvider.fake: "the courier",
}


async def courier_for(db: AsyncSession, order_id: int) -> Delivery | None:
    """The aggregator carrying this order, while one still is.

    `LIVE` is the tuple the dispatcher's own candidate query uses, so "is this
    order still being delivered" keeps one answer. A delivered or failed row
    returns nothing: a finished journey has no rider to point at, which is the
    rule `position_of` already applies to a run.
    """
    return (
        await db.execute(
            select(Delivery).where(
                Delivery.order_id == order_id,
                Delivery.status.in_(LIVE),
            )
        )
    ).scalars().first()


def rider_name_of(delivery: Delivery | None) -> str | None:
    """The courier's rider, first name only, once one is actually assigned.

    First name only is the same courtesy `read_tracking` extends to a
    restaurant's own rider: the diner needs somebody to greet at the door, not
    a personnel record.

    ⚠️ AND NEVER THE PHONE NUMBER, though `deliveries.courier_phone` holds one.
    The self-delivery page does not publish a rider's number either, and a
    courier's own tracking page carries a masked call button — handing out the
    raw mobile of somebody who never agreed to that is a worse trade than one
    extra tap.
    """
    if delivery is None or delivery.status not in NAMED:
        return None
    name = (delivery.courier_name or "").strip()
    return name.split()[0] if name else None


def courier_link_of(delivery: Delivery | None) -> str | None:
    """The provider's own live tracking page, when it gave us one.

    ⚠️ UNVERIFIED AGAINST PIDGE. `pidge._booking` reads `trip.tracking_url`,
    which is a guess-shaped line in the one file whose header insists every
    contract was measured rather than remembered. If Pidge returns no such
    field this is simply `None` and the diner still gets the rider's name and
    the status — so the unknown costs a feature, not a page.
    """
    if delivery is None:
        return None
    return (delivery.tracking_url or "").strip() or None


def courier_label_of(delivery: Delivery | None) -> str | None:
    if delivery is None or delivery.provider is None:
        return None
    return COURIER_LABELS.get(delivery.provider, delivery.provider.value)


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
