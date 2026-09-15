"""Order listing and status transitions, scoped to the caller's restaurant.

Status changes go through `OrderService.set_status()`, not through a direct
assignment here. That was not always true, and the difference mattered twice:

**No event was emitted.** This endpoint is the *only* way a restaurant moves an
order, and assigning `order.status` directly meant `order.status_changed` never
reached the outbox. The whole Event Hubs path existed and no status change ever
travelled it.

**No transition was validated.** `OrderService._ALLOWED` was never consulted, so
the console could move an order backwards out of a terminal state — which is
exactly why the old "Reopen" button appeared to work while the service would
have refused it.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.db import get_session
from app.core.tenancy import RestaurantId
from app.models import Order, OrderStatus
from app.orders.service import InvalidTransition, OrderService
from app.schemas.order import OrderOut, OrderStatusUpdate
from app.schemas.self_delivery import RunLink

router = APIRouter(prefix="/api/orders", tags=["orders"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def _get_owned_order(db: AsyncSession, order_id: int, rid: int) -> Order:
    result = await db.execute(
        select(Order)
        .where(Order.id == order_id, Order.restaurant_id == rid)
        .options(
            selectinload(Order.items),
            selectinload(Order.deliveries),
            # One row per order, and the console reads it on every card.
            # Pings are deliberately NOT loaded — see `RunOut`.
            selectinload(Order.runs),
        )
        # After a PATCH the identity map still holds this order with its old
        # collections, and returning those makes a change that landed look like
        # one that did not. The same flag `app/api/menu.py` needed.
        .execution_options(populate_existing=True)
    )
    order = result.scalar_one_or_none()
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    return order


@router.get("", response_model=list[OrderOut])
async def list_orders(
    db: SessionDep,
    rid: RestaurantId,
    status_filter: Annotated[OrderStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 100,
) -> list[Order]:
    # ⚠️ **AN UNPAID ORDER IS NOT THE KITCHEN'S BUSINESS.** It exists so it can
    # be paid for — it is what mints the gateway id and what the webhook comes
    # back to — but showing it here would put food on a pass that nobody has
    # paid for, which is the single thing `pending_payment` exists to prevent.
    # Excluded here rather than in a caller, because this is the only query the
    # console board is built from.
    query = (
        select(Order)
        .where(
            Order.restaurant_id == rid,
            Order.status != OrderStatus.pending_payment,
        )
        .options(
            selectinload(Order.items),
            selectinload(Order.deliveries),
            # One row per order, and the console reads it on every card.
            # Pings are deliberately NOT loaded — see `RunOut`.
            selectinload(Order.runs),
        )
        .order_by(Order.created_at.desc())
        .limit(limit)
    )
    if status_filter is not None:
        query = query.where(Order.status == status_filter)

    result = await db.execute(query)
    return list(result.scalars().all())


@router.get("/{order_id}", response_model=OrderOut)
async def get_order(order_id: int, db: SessionDep, rid: RestaurantId) -> Order:
    return await _get_owned_order(db, order_id, rid)


@router.patch("/{order_id}", response_model=OrderOut)
async def update_status(
    order_id: int, body: OrderStatusUpdate, db: SessionDep, rid: RestaurantId
) -> Order:
    # Resolve by id first, because that is what the console holds, and because
    # this is also the tenant check: a 404 for both "no such order" and "not
    # yours" is the rule the rest of the tenant-scoped code follows.
    order = await _get_owned_order(db, order_id, rid)

    # A rejection without a reason is the message that generates a phone call.
    # Required here rather than defaulted, so the console cannot quietly send
    # "cancelled" with nothing attached.
    if body.status is OrderStatus.cancelled and body.reason is None:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_CONTENT,
            "A reason is required when rejecting an order.",
        )

    try:
        # `set_status` owns the transition table, the `completed_at` stamp and
        # the outbox event, all in one transaction. Reaching around it is what
        # left the event stream empty.
        await OrderService(db).set_status(
            rid, order.code, body.status, reason=body.reason
        )
    except InvalidTransition as exc:
        # 409 rather than 400: the request is well-formed and the order exists,
        # it just cannot go there from where it is. The console is built so this
        # is unreachable — its advance button comes from `nextStatus()` — but a
        # stale tab can still send one, and it must be refused rather than
        # silently applied.
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc

    # Re-read rather than return the service's object: accepting an order now
    # also writes a `deliveries` row, and the courier card would be missing
    # from the very response that caused it.
    return await _get_owned_order(db, order_id, rid)


# ------------------------------------------------------- the rider's link, by hand
#
# ⚠️ THE FALLBACK THAT MAKES THE FEATURE WORK TODAY, and it is not a nicety.
# `app/self_delivery/notify.py` sends the link automatically from NOKVO's own
# number — but only once `SELF_DELIVERY_TEMPLATE` names a template Meta has
# approved, AND `PLATFORM_PHONE_NUMBER_ID` points at a number allowed to message
# the rider. Today that is a Meta TEST number, which may only reach a handful of
# pre-registered recipients (`app/identity/sender.py` records how that was
# discovered). Until a production number clears review, this endpoint is how a
# kitchen gets the link onto its rider's phone: one tap, from the restaurant's
# own WhatsApp.
#
# The same judgement README §49 made when it put the COURIER tracking link on
# the console rather than on the diner's phone, for the identical reason.


@router.post("/{order_id}/rider-link", response_model=RunLink)
async def rider_link(order_id: int, db: SessionDep, rid: RestaurantId) -> RunLink:
    """Mint a link for this order's rider and return it ONCE.

    ⚠️ CALLING THIS AGAIN PRODUCES A DIFFERENT LINK AND KILLS THE PREVIOUS ONE.
    Only the HMAC is stored, so there is no "show me the link again" — and
    rotating is the intent rather than a side effect: the button is pressed
    precisely because the first message did not arrive.

    Refused once the rider has started, because by then somebody demonstrably
    has a working link and revoking it strands them at a door.
    """
    from app.models.self_delivery import LIVE_RUN, DeliveryPartner, DeliveryRun
    from app.self_delivery import runs

    order = await _get_owned_order(db, order_id, rid)

    run = (
        await db.execute(
            select(DeliveryRun).where(
                DeliveryRun.order_id == order.id,
                DeliveryRun.status.in_(LIVE_RUN),
            )
        )
    ).scalars().first()

    if run is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "There is no rider on this order. Mark it Ready first — and check "
            "a delivery rider is registered for this restaurant.",
        )

    try:
        token = runs.mint_link(run)
    except runs.RunFinished as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc

    # Cleared so the automatic sender picks this run up again if it is still
    # waiting on a template — the manual link and the automatic one are the same
    # link, not two competing ones.
    run.failed_at = None
    await db.commit()

    partner = (
        await db.get(DeliveryPartner, run.partner_id) if run.partner_id else None
    )
    url = runs.link_for(token)

    return RunLink(
        url=url,
        partner_name=partner.name if partner else None,
        partner_phone=run.partner_phone,
        whatsapp_url=_wa_link(run.partner_phone, order.code, url),
        expires_at=run.expires_at,
    )


def _wa_link(phone: str | None, code: str, url: str) -> str | None:
    """`wa.me`, with the message already written.

    Opened from the restaurant's own phone, so no template, no window and no
    approval is involved — this is a human forwarding a link, which is what a
    kitchen does today anyway.
    """
    if not phone:
        return None
    from urllib.parse import quote

    text = f"Order {code} is ready for delivery. Open this to start: {url}"
    return f"https://wa.me/{phone}?text={quote(text)}"
