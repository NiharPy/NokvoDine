"""The rider's page, and the only four things it may do.

PUBLIC AND UNAUTHENTICATED, BY DESIGN. A restaurant's delivery rider has no
console account and should not need one — they are handed a link on WhatsApp
and they are standing next to a bike. The token in the path is the whole
credential, which makes every rule below a real one rather than a formality.

  * **A bad token is 404. So is an expired one, and so is a revoked one.**
    Three different facts, one answer, because the alternative tells an
    unauthenticated caller whether a token ever existed. Same rule as the
    tenant-scoped routes, for the same reason.
  * **The token is never echoed back.** Not in a response, not in a log line,
    not in an error. `app/self_delivery/tokens.py` explains why it is not even
    in the database.
  * **Rate limited.** The ping route especially: it is called every thirty
    seconds by design, so a broken client looping on it is the expected failure
    rather than an exotic one.

WHAT THE RIDER MAY CHANGE, AND WHY IT IS MORE THAN A COURIER MAY.
`app/delivery/status.py` refuses to let a courier's `delivered` callback
complete an order, because `COUNTED` derives a restaurant's revenue from
`OrderStatus` and a third party must not close somebody's books. A
self-delivery rider is not a third party — they are the restaurant's own staff
— so `deliver` does complete the order. The asymmetry is deliberate and is
argued at `app/self_delivery/runs.py:deliver`.
"""

from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession
from typing import Annotated

from app.core.config import settings
from app.core.db import get_session
from app.core.ratelimit import SlidingWindow, limiter
from app.models.order import Order
from app.models.restaurant import Restaurant
from app.models.self_delivery import DeliveryRun
from app.schemas.self_delivery import (
    FeedbackIn,
    PingIn,
    RunItemOut,
    RunOut,
    TrackOut,
)
from app.self_delivery import runs, tracking

log = logging.getLogger("nokvo.api.self_delivery")

router = APIRouter(prefix="/api/track", tags=["self-delivery"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]

#: Generous, because the page polls. A rider on a moving bike reports every
#: thirty seconds and reloads whenever the signal drops, so the limit is here to
#: stop a runaway client rather than to ration a human.
_LIMIT = SlidingWindow(limit=120, window=60.0)

_limited = Depends(limiter(_LIMIT, "delivery updates"))


def directions_url(order: Order) -> str | None:
    """Maps, pointed at the door.

    ⚠️ COORDINATES WHEN THERE ARE ANY, THE TYPED ADDRESS OTHERWISE, and the
    fallback is the normal case rather than the exception —
    `app/models/order.py` records that a null `delivery_lat` is what an address
    a diner typed and nothing geocoded looks like. A `dir/` link with an empty
    destination opens Maps at the rider's own location with no route, which
    reads as the link being broken.
    """
    base = "https://www.google.com/maps/dir/?api=1&destination="
    if order.delivery_lat is not None and order.delivery_lng is not None:
        return f"{base}{order.delivery_lat},{order.delivery_lng}"
    if order.delivery_address_text:
        from urllib.parse import quote

        return f"{base}{quote(order.delivery_address_text)}"
    return None


async def _view(db: AsyncSession, run: DeliveryRun) -> RunOut:
    """The run, as the rider's page sees it."""
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    order = (
        await db.execute(
            select(Order)
            .where(Order.id == run.order_id)
            .options(selectinload(Order.items))
        )
    ).scalars().one()
    restaurant = await db.get(Restaurant, run.restaurant_id)

    return RunOut(
        status=run.status,
        order_status=order.status,
        code=order.code,
        restaurant_name=restaurant.name if restaurant else "",
        items=[
            RunItemOut(
                name=item.name,
                qty=item.qty,
                options=[
                    str(chosen.get("name", ""))
                    for chosen in (item.options or [])
                    if chosen.get("name")
                ],
            )
            for item in order.items
        ],
        total_paise=order.total_paise,
        delivery_paise=order.delivery_paise,
        address=order.delivery_address_text,
        lat=order.delivery_lat,
        lng=order.delivery_lng,
        directions_url=directions_url(order),
        diner_phone=order.diner_wa_id,
        diner_name=order.diner_name,
        expires_at=run.expires_at,
    )


async def _run_or_404(db: AsyncSession, token: str) -> DeliveryRun:
    try:
        return await runs.resolve(db, token)
    except runs.RunNotFound:
        # ⚠️ NEVER LOG THE TOKEN. A log line is a place a live delivery link
        # would sit in plaintext, which is the thing the hashing exists to
        # prevent.
        log.info("delivery link rejected: unknown, expired or revoked")
        raise HTTPException(
            status.HTTP_404_NOT_FOUND,
            "This delivery link has expired or is no longer valid. "
            "Ask the restaurant to send a new one.",
        ) from None


@router.get("/run/{token}", response_model=RunOut, dependencies=[_limited])
async def read_run(token: str, db: SessionDep) -> RunOut:
    """What the rider needs to see before touching anything."""
    return await _view(db, await _run_or_404(db, token))


@router.post("/run/{token}/start", response_model=RunOut, dependencies=[_limited])
async def start_run(token: str, db: SessionDep) -> RunOut:
    """The rider has the food. Advances the order to `out_for_delivery`."""
    run = await _run_or_404(db, token)
    try:
        await runs.start(db, run)
    except runs.RunFinished as exc:
        # 409, not 400: the request is well formed and the run exists, it just
        # cannot go there from where it is. The same code `PATCH /api/orders`
        # returns for an impossible transition.
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return await _view(db, run)


@router.post("/run/{token}/deliver", response_model=RunOut, dependencies=[_limited])
async def deliver_run(token: str, db: SessionDep) -> RunOut:
    """It is at the door. Completes the order."""
    run = await _run_or_404(db, token)
    try:
        await runs.deliver(db, run)
    except runs.RunFinished as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc
    return await _view(db, run)


@router.post(
    "/run/{token}/ping",
    status_code=status.HTTP_204_NO_CONTENT,
    dependencies=[_limited],
)
async def ping(token: str, body: PingIn, db: SessionDep) -> None:
    """Where the rider is.

    ⚠️ 204 WHETHER OR NOT THE PING WAS KEPT, and that is not laziness. A fix
    too vague to be a position, or a run that has finished, is dropped by
    `runs.record_ping` — and answering 4xx would make a browser that is simply
    indoors retry harder, or surface an error to a rider about something they
    cannot act on. The boundary that matters is enforced server-side; the
    client's job is only to keep offering.
    """
    run = await _run_or_404(db, token)
    await runs.record_ping(
        db, run, lat=body.lat, lng=body.lng, accuracy_m=body.accuracy
    )


# ------------------------------------------------------------ the diner's view
#
# ⚠️ NO EXPIRY ON THIS TOKEN, WHICH IS THE ONE PLACE IT DIFFERS FROM A RIDER'S.
# A rider's link is a key to change something and is useless an hour later;
# this one is a receipt, and a diner opening it next week to leave feedback they
# did not get to at the door is the thing working. What bounds the disclosure is
# that a rider's position stops being served the moment the trip ends.


async def _order_or_404(db: AsyncSession, token: str):
    try:
        return await tracking.resolve(db, token)
    except tracking.TrackingNotFound:
        log.info("tracking link rejected: unknown token")
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "We can't find that order."
        ) from None


@router.get("/order/{token}", response_model=TrackOut, dependencies=[_limited])
async def read_tracking(token: str, db: SessionDep) -> TrackOut:
    """Where the order is, and — while a trip is live — where the rider is."""
    from app.models.order import STATUS_LABELS
    from app.models.self_delivery import DeliveryPartner

    order = await _order_or_404(db, token)
    restaurant = await db.get(Restaurant, order.restaurant_id)

    run = await tracking.live_run(db, order.id)
    position = await tracking.position_of(db, run)

    rider_name = None
    if position is not None and run is not None and run.partner_id:
        partner = await db.get(DeliveryPartner, run.partner_id)
        # First name only. The diner needs somebody to greet at the door, not
        # a personnel record.
        rider_name = partner.name.split()[0] if partner and partner.name else None

    # ⚠️ AND THE OTHER KIND OF RIDER. A courier delivery has no `DeliveryRun`,
    # so everything above resolves to None for one and this page showed an
    # aggregator order no rider at all. Asked second, never instead: a live run
    # is the restaurant's own rider and it wins, because we have their actual
    # position and a courier's we do not.
    carrier = await tracking.courier_for(db, order.id)
    courier_rider = tracking.rider_name_of(carrier)
    courier_url = tracking.courier_link_of(carrier)
    if rider_name is None:
        rider_name = courier_rider

    given = await tracking.feedback_for(db, order.id)

    return TrackOut(
        code=order.code,
        status=order.status,
        status_label=STATUS_LABELS[order.status],
        restaurant_name=restaurant.name if restaurant else "",
        total_paise=order.total_paise,
        address=order.delivery_address_text,
        rider_lat=position[0] if position else None,
        rider_lng=position[1] if position else None,
        rider_km_away=tracking.distance_to_door(order, position),
        rider_name=rider_name,
        courier_tracking_url=courier_url,
        # Named only when it buys the diner something — a page to open or a
        # person to expect. A `pending` row is a dispatch no courier has taken.
        courier_label=(
            tracking.courier_label_of(carrier)
            if (courier_url or courier_rider) else None
        ),
        can_review=tracking.can_review(order),
        my_rating=given.rating if given else None,
        my_comment=given.comment if given else None,
    )


@router.post(
    "/order/{token}/feedback", response_model=TrackOut, dependencies=[_limited]
)
async def leave_feedback(
    token: str, body: FeedbackIn, db: SessionDep
) -> TrackOut:
    """Rate the order. Submitting twice CORRECTS the first answer.

    Refused before the food arrives: a rating collected mid-cook is a rating of
    the wait, and the restaurant cannot tell the difference afterwards.
    """
    order = await _order_or_404(db, token)
    if not tracking.can_review(order):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "You can leave feedback once the order has arrived.",
        )

    comment = (body.comment or "").strip() or None
    await tracking.leave_feedback(db, order, rating=body.rating, comment=comment)
    return await read_tracking(token, db)


# ------------------------------------------------------------------ the map
#
# ⚠️ PROXIED SO THE KEY STAYS SERVER-SIDE. `google_places_api_key` is a
# server-side credential (`app/chat/places.py` spends it on Places lookups), and
# putting it in a page as a `NEXT_PUBLIC_*` value would publish it to every
# viewer of every tracking link. A rendered image costs one request per poll and
# leaks nothing.
#
# ⚠️ AND SO THE POSITION IS FILTERED THE SAME WAY THE JSON IS. If the browser
# built its own map URL from `rider_lat`/`rider_lng`, the rule that a rider's
# position stops being served when the trip ends would live in two places. Here
# there is one gate, and it is `tracking.position_of`.

#: Static Maps caps at 640×640 on the free tier; 2x scale renders that sharply
#: on a phone without asking for a size the API refuses.
_MAP_SIZE = "600x320"


@router.get("/order/{token}/map.png", dependencies=[_limited])
async def tracking_map(token: str, db: SessionDep):
    """A map of the door and, while the trip is live, the rider.

    404 rather than a placeholder image when there is nothing to draw: a page
    that has no map should render no map, and a grey square that looks like a
    failed tile is worse than an absence the layout accounts for.
    """
    import httpx
    from fastapi.responses import Response

    if not settings.google_places_api_key:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "Maps are not configured."
        )

    order = await _order_or_404(db, token)
    position = await tracking.position_of(
        db, await tracking.live_run(db, order.id)
    )

    markers = []
    if order.delivery_lat is not None and order.delivery_lng is not None:
        markers.append(
            f"color:0x111827|label:D|{order.delivery_lat},{order.delivery_lng}"
        )
    if position is not None:
        markers.append(f"color:0x059669|label:R|{position[0]},{position[1]}")

    if not markers:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Nothing to show yet.")

    params: list[tuple[str, str]] = [
        ("size", _MAP_SIZE),
        ("scale", "2"),
        ("key", settings.google_places_api_key),
    ]
    params.extend(("markers", marker) for marker in markers)
    # With one marker Google needs to be told how far to zoom out; with two it
    # frames them itself, and forcing a zoom would crop one of them off.
    if len(markers) == 1:
        params.append(("zoom", "15"))

    try:
        async with httpx.AsyncClient(timeout=10.0) as http:
            rendered = await http.get(
                "https://maps.googleapis.com/maps/api/staticmap", params=params
            )
    except httpx.HTTPError as exc:
        log.warning("static map fetch failed: %s", exc)
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "Could not draw the map."
        ) from exc

    if rendered.status_code != 200:
        # Google returns its refusals as TEXT, not an image — a billing problem
        # or a disabled API arrives as a 403 with a sentence in it. Passing that
        # through as `image/png` would render a broken image and hide the one
        # thing that says what to fix.
        log.warning(
            "static map refused (%s): %s",
            rendered.status_code, rendered.text[:200],
        )
        raise HTTPException(
            status.HTTP_502_BAD_GATEWAY, "Could not draw the map."
        )

    return Response(
        content=rendered.content,
        media_type="image/png",
        # Short: the rider moves. Long enough that a page polling every fifteen
        # seconds does not spend a Google request on every one of them.
        headers={"Cache-Control": "private, max-age=15"},
    )
