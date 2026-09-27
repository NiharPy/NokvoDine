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

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from fastapi.responses import StreamingResponse
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker
from typing import Annotated

from app.core.config import settings
from app.core.db import get_session, get_sessionmaker
from app.core.ratelimit import SlidingWindow, limiter
from app.models.order import Order, OrderStatus
from app.models.restaurant import Restaurant
from app.models.self_delivery import DeliveryRun
from pydantic import BaseModel

from app.schemas.self_delivery import (
    FeedbackIn,
    MapFrameOut,
    PingIn,
    RunItemOut,
    RunOut,
    TrackOut,
    TrackPoint,
)
from app.self_delivery import mapframe, runs, tracking

log = logging.getLogger("nokvo.api.self_delivery")

router = APIRouter(prefix="/api/track", tags=["self-delivery"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]

#: For the SSE route only — see `app/core/db.py:get_sessionmaker`. A streaming
#: handler that took `SessionDep` would hold one pooled connection for as long
#: as a diner leaves the page open.
SessionMakerDep = Annotated[
    "async_sessionmaker[AsyncSession]", Depends(get_sessionmaker)
]

#: Generous, because these routes are called by machines on a human's behalf. A
#: rider on a moving bike reports whenever they have covered forty metres —
#: roughly every few seconds at speed, and not at all at a traffic light — and
#: reloads whenever the signal drops. The ceiling is here to stop a runaway
#: client, not to ration a human: two a second, sustained for a minute, is a
#: loop rather than a delivery.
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


#: The basemap the page asks for when it has not measured itself yet — a
#: phone-width map at a sane aspect. Clamped in `mapframe.frame_for` either way,
#: so a hand-typed size cannot ask Google for something it will refuse.
_DEFAULT_MAP_W = 600
_DEFAULT_MAP_H = 340

MapWidth = Annotated[int, Query(alias="w", ge=mapframe.MIN_SIZE, le=mapframe.MAX_SIZE)]
MapHeight = Annotated[int, Query(alias="h", ge=mapframe.MIN_SIZE, le=mapframe.MAX_SIZE)]


@router.get("/order/{token}", response_model=TrackOut, dependencies=[_limited])
async def read_tracking(
    token: str,
    db: SessionDep,
    w: MapWidth = _DEFAULT_MAP_W,
    h: MapHeight = _DEFAULT_MAP_H,
) -> TrackOut:
    """Where the order is, and — while a trip is live — where the rider is.

    `w`/`h` are the size of the map the page has room for, in CSS pixels. They
    change only which frame is suggested; every other field is the same answer
    at any size.
    """
    from app.models.order import status_label as _status_label
    from app.models.self_delivery import DeliveryPartner

    order = await _order_or_404(db, token)
    restaurant = await db.get(Restaurant, order.restaurant_id)

    run = await tracking.live_run(db, order.id)
    fix = await tracking.fix_of(db, run)
    position = (fix.lat, fix.lng) if fix else None
    trail = await tracking.trail_of(db, run)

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

    # What the map has to hold. While a rider is moving, the journey that
    # matters is rider-to-door and the kitchen is behind them — including it
    # would zoom the picture out to fit a building the diner has stopped caring
    # about. Before that, the two ends ARE the story.
    origin = (
        (restaurant.latitude, restaurant.longitude) if restaurant else (None, None)
    )
    door = (order.delivery_lat, order.delivery_lng)
    frame = mapframe.frame_for(
        [position, door] if position else [door, origin],  # type: ignore[list-item]
        width=w,
        height=h,
    )

    return TrackOut(
        code=order.code,
        status=order.status,
        status_label=_status_label(order),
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
        rider_reported_at=fix.recorded_at if fix else None,
        rider_accuracy_m=fix.accuracy_m if fix else None,
        rider_trail=[
            TrackPoint(
                lat=ping.lat,
                lng=ping.lng,
                at=ping.recorded_at,
                accuracy_m=ping.accuracy_m,
            )
            for ping in trail
        ],
        dest_lat=order.delivery_lat,
        dest_lng=order.delivery_lng,
        origin_lat=origin[0],
        origin_lng=origin[1],
        map=(
            MapFrameOut(
                center_lat=frame.center_lat,
                center_lng=frame.center_lng,
                zoom=frame.zoom,
                width=frame.width,
                height=frame.height,
                key=frame.key,
            )
            if frame
            else None
        ),
        can_review=tracking.can_review(order),
        my_rating=given.rating if given else None,
        my_comment=given.comment if given else None,
    )


# ------------------------------------------------------------------ live
#
# ⚠️ WHY A STREAM REPLACED A POLL. The page used to re-read this route every
# fifteen seconds and re-fetch a rendered map alongside it. That is the wrong
# shape twice over: a rider who has not moved costs two requests anyway, and a
# rider who HAS moved is invisible for up to fifteen seconds — on a page whose
# entire promise is "where is my rider right now". Held open, the server pushes
# the moment the answer changes and says nothing at all when it has not.
#
# The polling route above is still there, and not only for compatibility: it is
# the first paint (so the page renders before a stream connects) and it is the
# fallback for a network that eats `text/event-stream`, which some Indian mobile
# proxies do.

#: How often the stream looks for a change. A rider reports every few seconds,
#: so this is the floor on how late the diner can be — and it is two indexed
#: single-row reads against a session that is opened and closed around them.
_STREAM_TICK = 2.5

#: A comment line, often enough that no proxy in between decides the connection
#: is idle and closes it. Costs one colon.
_STREAM_KEEPALIVE = 20.0

#: ⚠️ EVERY STREAM IS CLOSED AND REOPENED AT THIS AGE, DELIBERATELY. A phone
#: left on a table overnight otherwise holds a connection forever, and a
#: connection that has been open for hours is the one most likely to be a dead
#: socket nobody has noticed. `EventSource` reconnects on its own when the
#: server closes, so the cost of a cycle is one request an hour and the benefit
#: is that a leaked connection cannot outlive it.
_STREAM_MAX_AGE = 3600.0


def _sse(event: str, payload: object) -> str:
    return f"event: {event}\ndata: {json.dumps(payload, default=str)}\n\n"


@router.get("/order/{token}/stream", dependencies=[_limited])
async def stream_tracking(
    token: str,
    request: Request,
    sessions: SessionMakerDep,
    w: MapWidth = _DEFAULT_MAP_W,
    h: MapHeight = _DEFAULT_MAP_H,
):
    """The same answer as `GET /order/{token}`, pushed when it changes.

    Three events, and a client that understands only `tracking` still works:

      * `tracking` — the whole `TrackOut`, sent once on connect and then only
        when something in it differs. Whole rather than a delta because the
        page has to survive a reconnect that missed messages, and a 600-byte
        object every few minutes is not worth a patch protocol.
      * `settled` — the order is delivered or cancelled. Nothing further can
        change, so the page stops reconnecting rather than being told the same
        thing forever on somebody's battery.
      * `gone` — the token stopped resolving. The page says so instead of
        retrying a 404 for an hour.
    """
    async def events():
        # `retry` is the browser's reconnect delay, and it is stated rather than
        # defaulted: Chrome's own default is three seconds, Safari's is far
        # longer, and a rider's position is not worth a ten-second gap.
        yield "retry: 3000\n\n"

        previous: str | None = None
        started = asyncio.get_running_loop().time()
        spoke = started

        while True:
            now = asyncio.get_running_loop().time()
            if await request.is_disconnected() or now - started > _STREAM_MAX_AGE:
                return

            # ⚠️ A SESSION PER TICK, NEVER ONE FOR THE STREAM. `get_sessionmaker`
            # in `app/core/db.py` argues it: a dependency that yields is not
            # released until the response ends, and this response ends when the
            # diner closes the tab.
            async with sessions() as db:
                try:
                    current = await read_tracking(token, db, w, h)
                except HTTPException as refused:
                    if refused.status_code == status.HTTP_404_NOT_FOUND:
                        yield _sse("gone", {"message": refused.detail})
                        return
                    raise

            payload = current.model_dump(mode="json")
            encoded = json.dumps(payload, sort_keys=True, default=str)

            if encoded != previous:
                previous = encoded
                spoke = now
                yield _sse("tracking", payload)
            elif now - spoke >= _STREAM_KEEPALIVE:
                spoke = now
                yield ": still here\n\n"

            if current.status in (OrderStatus.completed, OrderStatus.cancelled):
                yield _sse("settled", {"status": current.status.value})
                return

            await asyncio.sleep(_STREAM_TICK)

    return StreamingResponse(
        events(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache, no-transform",
            "Connection": "keep-alive",
            # Azure Container Apps does not buffer, but an nginx in front of it
            # would — and a buffered SSE stream is a page that shows nothing for
            # a minute and then everything at once.
            "X-Accel-Buffering": "no",
        },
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


# --------------------------------------------------------------- the map key
#
# ⚠️ SERVED AT RUNTIME RATHER THAN BAKED INTO THE BUNDLE, which is a deployment
# decision and not a security one. `frontend/Dockerfile` records the trap:
# `NEXT_PUBLIC_*` is inlined at BUILD time, so a key delivered that way cannot
# be added, rotated or revoked without rebuilding and redeploying the frontend
# image. Every other credential in this system lives in the backend's
# environment; this one now does too, and turning the interactive map on is a
# backend restart.
#
# ⚠️ AND IT IS PUBLIC BY CONSTRUCTION, WHICH IS NOT THE SAME AS UNPROTECTED. A
# Maps JavaScript key is fetched by every viewer of every page that draws a map
# — there is no version of this API where the browser does not hold the key.
# What protects it is the HTTP-referrer restriction set on it in Google Cloud
# Console, so an endpoint that hands it out is no more exposed than the script
# tag that would otherwise carry it.


class MapConfigOut(BaseModel):
    """How the diner's page should draw its map."""

    #: The Maps JavaScript key, or null when none is configured — in which case
    #: the page falls back to the server-proxied static basemap and the map is a
    #: picture rather than something you can pan.
    browser_key: str | None = None


@router.get("/map-config", response_model=MapConfigOut, dependencies=[_limited])
async def map_config() -> MapConfigOut:
    """The browser key for the interactive map, if there is one."""
    key = (settings.google_maps_browser_key or "").strip()

    # ⚠️ THE ONE MISCONFIGURATION WORTH REFUSING RATHER THAN SERVING. Pasting
    # the Places key in here is the obvious mistake — it is the Google key
    # already in the environment — and it would publish, at an unauthenticated
    # URL, a credential whose only protection is an IP restriction the browser
    # can never satisfy. Every Places lookup in the system is then billable by
    # anybody who opens a tracking link. Falling back to the static map costs a
    # feature; serving this costs money and cannot be noticed from the page.
    if key and key == (settings.google_places_api_key or "").strip():
        log.error(
            "google_maps_browser_key is the same string as "
            "google_places_api_key — refusing to serve it. The browser key "
            "must be a SEPARATE key restricted to HTTP referrers and to the "
            "Maps JavaScript API; see app/core/config.py."
        )
        return MapConfigOut(browser_key=None)

    return MapConfigOut(browser_key=key or None)


# ------------------------------------------------------------------ the map
#
# ⚠️ PROXIED SO THE KEY STAYS SERVER-SIDE. `google_places_api_key` is a
# server-side credential (`app/chat/places.py` spends it on Places lookups), and
# putting it in a page as a `NEXT_PUBLIC_*` value would publish it to every
# viewer of every tracking link. A rendered image leaks nothing.
#
# ⚠️ AND IT IS NOW A BASEMAP WITH NOTHING DRAWN ON IT. Markers used to be baked
# in here, which meant the rider only moved when a whole new image finished
# loading — a visible flash, a jump of a hundred metres, and one Google request
# per poll per open tab. The page draws its own markers now, over a frame this
# route renders and `app/self_delivery/mapframe.py` chooses; an unchanged frame
# is an unchanged URL and therefore no request at all.
#
# ⚠️ REMOVING THE MARKERS DID NOT MOVE THE PRIVACY RULE. It was here because a
# rider's position had to be filtered in exactly one place; it still is, and the
# place is still `tracking.fix_of`. What this route renders no longer depends on
# where anybody is — an empty street is an empty street.

#: Rendered at twice the requested size, which Static Maps calls `scale`. It
#: doubles the pixels, not the area: the frame is identical and the picture is
#: sharp on a phone that has been retina for fifteen years.
_MAP_SCALE = "2"

#: Restraint, not decoration. The markers this page draws on top are the
#: subject; Google's default pins for every dentist along the route are visual
#: noise competing with them at the same size and saturation.
_QUIET = (
    "feature:poi|element:labels|visibility:off",
    "feature:transit|visibility:off",
    "feature:administrative|element:labels|visibility:off",
)

#: The same map at night. The page runs on a warm-charcoal ground in dark mode
#: and a bright white rectangle in the middle of it is the single ugliest thing
#: a dark layout can contain.
_NIGHT = (
    "element:geometry|color:0x242021",
    "element:labels.text.fill|color:0x9a9086",
    "element:labels.text.stroke|color:0x242021",
    "feature:road|element:geometry|color:0x332e2c",
    "feature:road.arterial|element:geometry|color:0x3d3734",
    "feature:road.highway|element:geometry|color:0x4a423d",
    "feature:water|element:geometry|color:0x1a1718",
    "feature:landscape|element:geometry|color:0x2b2725",
)

#: And by day. Google's default is a cool blue-grey; everything else on this
#: page is warm paper, and a map that belongs to a different design system is
#: the thing that reads as "bad UI" before anybody can say why.
_DAY = (
    "element:geometry|color:0xf4efe6",
    "element:labels.text.fill|color:0x7b7166",
    "element:labels.text.stroke|color:0xf7f3eb",
    "feature:road|element:geometry|color:0xffffff",
    "feature:road.arterial|element:geometry|color:0xfdf8ef",
    "feature:road.highway|element:geometry|color:0xf6e6c8",
    "feature:water|element:geometry|color:0xd9e3e0",
    "feature:landscape|element:geometry|color:0xeee8dc",
)


@router.get("/order/{token}/map.png", dependencies=[_limited])
async def tracking_map(
    token: str,
    db: SessionDep,
    c: Annotated[str | None, Query(description="centre as lat,lng")] = None,
    z: Annotated[int | None, Query(description="zoom")] = None,
    s: Annotated[str | None, Query(description="size as WxH")] = None,
    theme: Annotated[str, Query(pattern="^(light|dark)$")] = "light",
):
    """The streets under the markers, for the frame the page is holding.

    The frame arrives in the query string so that a page which has not changed
    frame asks for a byte-identical URL and the browser answers it from cache.
    An absent or unparseable frame falls back to the one this order would be
    given anyway, so a hand-typed link still renders a map.

    404 rather than a placeholder image when the order has no coordinates at
    all: a page with no map should render no map, and a grey rectangle that
    looks like a failed tile is worse than an absence the layout accounts for.
    """
    import httpx
    from fastapi.responses import Response

    if not settings.google_places_api_key:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "Maps are not configured."
        )

    order = await _order_or_404(db, token)
    restaurant = await db.get(Restaurant, order.restaurant_id)
    position = await tracking.position_of(
        db, await tracking.live_run(db, order.id)
    )

    origin = (
        (restaurant.latitude, restaurant.longitude) if restaurant else (None, None)
    )
    door = (order.delivery_lat, order.delivery_lng)
    anchors = [door, origin, position or (None, None)]

    frame = mapframe.parse(c, z, s)
    # ⚠️ VALIDATED, NEVER TRUSTED. Without `accepts` this is an open Static Maps
    # proxy billed to us: anyone holding one tracking token could name any
    # centre on Earth and fetch images at our expense. A frame that is not near
    # this order is not refused with a 400 — it is quietly replaced by the right
    # one, because the only caller that can send a wrong frame is a stale tab.
    if frame is None or not mapframe.accepts(frame, anchors):
        frame = mapframe.frame_for(
            [position, door] if position else [door, origin],  # type: ignore[list-item]
            width=_DEFAULT_MAP_W,
            height=_DEFAULT_MAP_H,
        )

    if frame is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Nothing to show yet.")

    params: list[tuple[str, str]] = [
        ("center", f"{frame.center_lat},{frame.center_lng}"),
        ("zoom", str(frame.zoom)),
        ("size", f"{frame.width}x{frame.height}"),
        ("scale", _MAP_SCALE),
        ("key", settings.google_places_api_key),
    ]
    palette = _NIGHT if theme == "dark" else _DAY
    params.extend(("style", rule) for rule in (*_QUIET, *palette))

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
        # ⚠️ LONG, WHICH IT COULD NOT BE BEFORE. The rider used to be part of
        # this image, so it went stale in seconds; now it is streets, and
        # streets do not move. The URL changes when the frame changes, so a
        # cached copy is never the wrong picture — it is the same picture the
        # markers were already sitting on.
        headers={"Cache-Control": "private, max-age=600"},
    )
