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

router = APIRouter(prefix="/api/orders", tags=["orders"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def _get_owned_order(db: AsyncSession, order_id: int, rid: int) -> Order:
    result = await db.execute(
        select(Order)
        .where(Order.id == order_id, Order.restaurant_id == rid)
        .options(selectinload(Order.items), selectinload(Order.deliveries))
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
    query = (
        select(Order)
        .where(Order.restaurant_id == rid)
        .options(selectinload(Order.items), selectinload(Order.deliveries))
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
