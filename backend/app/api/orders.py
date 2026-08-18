"""Order listing and status transitions, scoped to the caller's restaurant."""

from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.db import get_session
from app.core.tenancy import RestaurantId
from app.models import Order, OrderStatus
from app.schemas.order import OrderOut, OrderStatusUpdate

router = APIRouter(prefix="/api/orders", tags=["orders"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def _get_owned_order(db: AsyncSession, order_id: int, rid: int) -> Order:
    result = await db.execute(
        select(Order)
        .where(Order.id == order_id, Order.restaurant_id == rid)
        .options(selectinload(Order.items))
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
        .options(selectinload(Order.items))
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
    order = await _get_owned_order(db, order_id, rid)

    order.status = body.status
    # completed_at is set on the way in and cleared on the way out, so
    # re-opening an order doesn't leave a stale completion timestamp behind.
    order.completed_at = (
        datetime.now(UTC) if body.status is OrderStatus.completed else None
    )

    await db.commit()
    await db.refresh(order)
    return order
