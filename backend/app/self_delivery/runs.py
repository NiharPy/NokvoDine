"""One rider, one order, one trip — and what the rider is allowed to change.

⚠️ NOTHING HERE WRITES `orders.status`. Every move goes through
`OrderService.set_status`, which owns the transition table, the outbox event and
the diner's notification in one transaction. `app/delivery/status.py` follows
the identical rule for courier callbacks, and it exists because reaching around
`set_status` is what once left the entire event stream empty while every order
moved correctly.

WHAT A RIDER MAY DO, AND WHERE IT STOPS

    Start delivery   ->  order becomes `out_for_delivery`
    Mark delivered   ->  order becomes `completed`

The second differs from a courier's `delivered` callback, deliberately.
`app/delivery/status.py` refuses to complete an order on a courier saying
"dropped off", because `COUNTED` derives a restaurant's revenue from
`OrderStatus` and a third party must not close their books. A self-delivery
rider is not a third party — they are the restaurant, holding the restaurant's
phone — so their word is the restaurant's word and completion is theirs to give.

IDEMPOTENCY IS BY THE ROW'S OWN STATUS, not by a seen-set. A rider on a phone
with one bar will double-tap, and a page that reloads mid-request will retry, so
a repeated `start` or `deliver` is the normal case rather than an attack. The
answer to "has this already happened" is on the run.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import FulfilmentMode, Order, OrderStatus
from app.models.restaurant import Restaurant
from app.models.self_delivery import (
    LIVE_RUN,
    DeliveryPartner,
    DeliveryPing,
    DeliveryRun,
    RunStatus,
)
from app.self_delivery import tokens

log = logging.getLogger("nokvo.self_delivery.runs")

#: A fix vaguer than this is not a position. Two kilometres of uncertainty drawn
#: as a dot is a lie the diner's page would tell confidently, and a handset
#: indoors reports exactly that while it waits for GPS.
MAX_ACCURACY_M = 2_000.0


def _now() -> datetime:
    return datetime.now(UTC)


class RunError(Exception):
    """Something the rider's page has to be told, in words a rider can act on."""


class RunNotFound(RunError):
    """Bad token, expired token, or a run that has been superseded.

    ⚠️ ONE EXCEPTION FOR ALL THREE, and the API turns it into 404 rather than
    403 or 410. Distinguishing them tells an unauthenticated caller whether a
    token ever existed, which is the fact worth protecting — the same rule the
    tenant-scoped routes follow.
    """


class RunFinished(RunError):
    """The trip is over, or the order was cancelled underneath it."""


# --------------------------------------------------------------------- offering


async def offer(db: AsyncSession, order: Order) -> DeliveryRun | None:
    """Write a run for this order, in the CALLER'S transaction. No network.

    Called from `OrderService._queue_self_delivery` on the transition into
    `ready`, beside the status change, the outbox event and the diner's
    notification — four writes, one unit of work.

    Returns None, quietly, in every case where there is nobody to offer it to.
    A restaurant that has not registered a rider is not an error state: it is
    every restaurant on the day this shipped, and raising would break marking an
    order ready for all of them.
    """
    # ⚠️ **NOBODY CARRIES A TAKEAWAY ORDER, AND THIS GUARD HAD NO COUNTERPART
    # UNTIL TAKEAWAY EXISTED.** `OrderService._queue_delivery` has refused an
    # addressless order since it was written — "Two of the three placement
    # paths never ask for an address" — but that check lives in the COURIER
    # hook, and the two hooks are documented as mutually exclusive, so it never
    # propagated here. Since README §145 every restaurant is `self_delivery`,
    # so without this line marking a takeaway order `ready` would offer it to
    # the kitchen's own rider, put a delivery link on their phone and light up
    # "Send to rider" on the board — for food somebody is standing at the
    # counter waiting to collect.
    #
    # ⚠️ AND IT READS THE MODE, NOT THE ADDRESS. A delivery order whose address
    # nobody could geocode still needs a rider; `app/chat/places.py` insists a
    # deployment with no Places key must keep taking orders, so a null address
    # is a normal delivery, not a collection. See `FulfilmentMode`.
    if order.fulfilment_mode is FulfilmentMode.takeaway:
        return None

    restaurant = await db.get(Restaurant, order.restaurant_id)
    if restaurant is None or not restaurant.self_delivery:
        return None

    if await _live_run(db, order.id) is not None:
        # Somebody is already carrying it. `uq_live_run_per_order` would refuse
        # the insert anyway; this turns a constraint violation into a no-op,
        # because the realistic cause is a console double-tap rather than a bug.
        return None

    partner = await _next_partner(db, order.restaurant_id)
    if partner is None:
        log.info(
            "order %s is ready but restaurant %s has no active rider",
            order.code, order.restaurant_id,
        )
        return None

    run = DeliveryRun(
        order_id=order.id,
        restaurant_id=order.restaurant_id,
        partner_id=partner.id,
        # Snapshotted beside the foreign key, so correcting a typo in the
        # partner row next week does not rewrite who was actually messaged
        # today — `orders.delivery_address_text`'s reasoning exactly.
        partner_phone=partner.phone,
        status=RunStatus.offered,
        expires_at=tokens.expiry(),
    )
    db.add(run)
    return run


async def _next_partner(
    db: AsyncSession, restaurant_id: int
) -> DeliveryPartner | None:
    """Whose turn it is.

    ⚠️ THE OLDEST ACTIVE RIDER, WHICH IS NOT A ROTA AND DOES NOT PRETEND TO BE.
    Most kitchens have one rider, and for them any rule is the same rule. For a
    kitchen with three, this always picks the same person — which is wrong, and
    is wrong VISIBLY: the console shows who each order went to, so it is a
    complaint rather than a silent imbalance. A real rota needs to know who is
    on shift and who is already carrying something, and neither fact is
    collected yet. Guessing at one now would bake a rule nobody chose.
    """
    return (
        await db.execute(
            select(DeliveryPartner)
            .where(
                DeliveryPartner.restaurant_id == restaurant_id,
                DeliveryPartner.active.is_(True),
            )
            .order_by(DeliveryPartner.created_at, DeliveryPartner.id)
            .limit(1)
        )
    ).scalars().first()


async def _live_run(db: AsyncSession, order_id: int) -> DeliveryRun | None:
    return (
        await db.execute(
            select(DeliveryRun).where(
                DeliveryRun.order_id == order_id,
                DeliveryRun.status.in_(LIVE_RUN),
            )
        )
    ).scalars().first()


# ------------------------------------------------------------------ the link


def mint_link(run: DeliveryRun) -> str:
    """A fresh token for this run. Returns the plaintext, ONCE.

    ⚠️ THE PLAINTEXT IS NEVER STORED AND CANNOT BE RECOVERED. Only the HMAC
    goes on the row, so this is the single moment the link exists — hand it
    straight to a message or an HTTP response and hold it nowhere else. Calling
    again produces a DIFFERENT link and kills the previous one.

    Refused once the run is `started`, because by then somebody demonstrably has
    a working link and revoking it mid-delivery strands a rider at a door.
    """
    if run.status is not RunStatus.offered:
        raise RunFinished("This delivery has already started.")

    token = tokens.mint()
    run.token_hash = tokens.fingerprint(token)
    # A re-mint restarts the clock too. The link is only useful from the moment
    # it reaches somebody, and the old expiry was set against a message that
    # evidently never arrived.
    run.expires_at = tokens.expiry()
    return token


def link_for(token: str) -> str:
    """The URL a rider opens.

    One `PUBLIC_BASE_URL` serves the console and `/api/*` alike through the dev
    tunnel (`frontend/next.config.ts`), so this needs no setting of its own —
    and a second base URL that must always equal the first is a bug factory.
    """
    from app.core.config import settings

    return f"{settings.public_base_url.rstrip('/')}/r/{token}"


async def resolve(db: AsyncSession, token: str) -> DeliveryRun:
    """The run this link opens, or `RunNotFound`.

    ⚠️ LOOKED UP BY THE HASH, NEVER BY SCANNING AND COMPARING. The column is
    unique and indexed, so this is one index probe — and the comparison happens
    inside the database on a value an attacker cannot influence the timing of.
    """
    if not token:
        raise RunNotFound("No such delivery.")

    run = (
        await db.execute(
            select(DeliveryRun).where(
                DeliveryRun.token_hash == tokens.fingerprint(token)
            )
        )
    ).scalars().first()

    if run is None:
        raise RunNotFound("No such delivery.")
    if tokens.expired(run.expires_at):
        # Deliberately the same message as a bad token. A caller who learns
        # "expired" has learned the token was real.
        raise RunNotFound("No such delivery.")
    return run


# ------------------------------------------------------------- what a rider does


async def start(db: AsyncSession, run: DeliveryRun) -> Order:
    """The rider has the food and is leaving. Order -> `out_for_delivery`.

    ⚠️ `set_status` FIRST, THE RUN SECOND, AND BOTH IN ONE COMMIT. If the order
    cannot move — cancelled while the rider was walking to the bike — the
    exception arrives before anything on the run is touched, so a refused start
    leaves no half-started trip behind.
    """
    from app.orders.service import InvalidTransition, OrderService

    order = await _order_for(db, run)

    if run.status is RunStatus.started:
        return order  # idempotent: a double tap on one bar of signal
    if run.status is not RunStatus.offered:
        raise RunFinished("This delivery is already finished.")

    try:
        # A no-op when the console already skipped the order forward — which is
        # legal, and means the rider is confirming rather than causing it.
        await OrderService(db).set_status(
            run.restaurant_id, order.code, OrderStatus.out_for_delivery
        )
    except InvalidTransition as exc:
        await _cancel(db, run, reason="order is no longer deliverable")
        await db.commit()
        raise RunFinished(
            "This order was cancelled. Check with the kitchen."
        ) from exc

    run.status = RunStatus.started
    run.started_at = _now()
    await db.commit()
    await db.refresh(order)
    return order


async def deliver(db: AsyncSession, run: DeliveryRun) -> Order:
    """It is at the door. Order -> `completed`.

    ⚠️ THIS COMPLETES THE ORDER, WHERE A COURIER'S `delivered` DOES NOT, and the
    asymmetry is the point. `app/delivery/status.py` refuses to let a third
    party close a restaurant's revenue line on its own say-so. A self-delivery
    rider is not a third party; they are the restaurant's own staff on the
    restaurant's own errand, and there is no settlement behind it to reconcile.
    """
    from app.orders.service import InvalidTransition, OrderService

    order = await _order_for(db, run)

    if run.status is RunStatus.delivered:
        return order  # idempotent
    if run.status is not RunStatus.started:
        raise RunFinished("Start the delivery before marking it delivered.")

    try:
        await OrderService(db).set_status(
            run.restaurant_id, order.code, OrderStatus.completed
        )
    except InvalidTransition as exc:
        raise RunFinished("This order can no longer be completed.") from exc

    run.status = RunStatus.delivered
    run.delivered_at = _now()
    await db.commit()
    await db.refresh(order)
    return order


async def record_ping(
    db: AsyncSession,
    run: DeliveryRun,
    *,
    lat: float,
    lng: float,
    accuracy_m: float | None = None,
) -> DeliveryPing | None:
    """Where the rider is. Written ONLY while the trip is under way.

    ⚠️ THE BOUNDARY IS ENFORCED HERE, NOT IN THE BROWSER. This is somebody's
    location history: the page stops calling when the run ends, but "the client
    stopped asking" is not a privacy guarantee — a tab left open, a retry queued
    offline, or anyone holding the token would keep writing. A run that is not
    `started` records nothing and says so by returning None.

    A fix vaguer than `MAX_ACCURACY_M` is dropped rather than stored. A handset
    indoors reports kilometres of uncertainty while it waits for GPS, and a map
    that draws that as a dot is confidently wrong about where somebody's dinner
    is.
    """
    if run.status is not RunStatus.started:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lng <= 180.0):
        return None
    if accuracy_m is not None and accuracy_m > MAX_ACCURACY_M:
        return None

    ping = DeliveryPing(run_id=run.id, lat=lat, lng=lng, accuracy_m=accuracy_m)
    db.add(ping)
    await db.commit()
    return ping


async def last_ping(db: AsyncSession, run_id: int) -> DeliveryPing | None:
    return (
        await db.execute(
            select(DeliveryPing)
            .where(DeliveryPing.run_id == run_id)
            .order_by(DeliveryPing.recorded_at.desc(), DeliveryPing.id.desc())
            .limit(1)
        )
    ).scalars().first()


# ------------------------------------------------------------------ cancelling


async def cancel_for_order(db: AsyncSession, order_id: int) -> int:
    """Kill any live run on this order. Returns how many.

    Called when an order is cancelled. A link that still works after the order
    it belongs to has gone is a page telling a rider to deliver food that will
    never be cooked — and, because `_CANCELLABLE_FROM` now includes `ready`, an
    order CAN be cancelled after its rider has been messaged.

    ⚠️ IN THE CALLER'S TRANSACTION, NO COMMIT. It runs inside `set_status`, and
    committing here would split the cancellation from the revocation.
    """
    runs = (
        await db.execute(
            select(DeliveryRun).where(
                DeliveryRun.order_id == order_id,
                DeliveryRun.status.in_(LIVE_RUN),
            )
        )
    ).scalars().all()

    for run in runs:
        await _cancel(db, run, reason="order cancelled")
    return len(runs)


async def _cancel(db: AsyncSession, run: DeliveryRun, *, reason: str) -> None:
    run.status = RunStatus.cancelled
    run.cancelled_at = _now()
    run.last_error = reason
    # ⚠️ THE LINK DIES WITH THE RUN. Clearing the hash is what actually revokes
    # it: `resolve` finds nothing, so the rider's open page stops working on its
    # next tap rather than on trust.
    run.token_hash = None


async def _order_for(db: AsyncSession, run: DeliveryRun) -> Order:
    order = await db.get(Order, run.order_id)
    if order is None:  # pragma: no cover — the FK cascades, so this is unreachable
        raise RunNotFound("No such delivery.")
    return order
