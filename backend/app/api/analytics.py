"""Analytics summary.

Aggregation runs in the database, not in Python over a full table scan — this
has to stay honest once a restaurant has thousands of orders.

Cancelled orders are excluded from revenue but counted nowhere else either;
only `new` and `completed` represent money the restaurant expects.
"""

from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.db import get_session
from app.core.tenancy import RestaurantId
from app.models import Order, OrderItem, OrderStatus
from app.schemas.order import AnalyticsSummary, TopItem

router = APIRouter(prefix="/api/analytics", tags=["analytics"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]

COUNTED = (OrderStatus.new, OrderStatus.completed)


@router.get("/summary", response_model=AnalyticsSummary)
async def summary(db: SessionDep, rid: RestaurantId) -> AnalyticsSummary:
    totals = (
        await db.execute(
            select(
                func.count(Order.id),
                func.coalesce(func.sum(Order.total_paise), 0),
                func.count(Order.id).filter(Order.status == OrderStatus.new),
                func.count(Order.id).filter(Order.status == OrderStatus.completed),
            ).where(Order.restaurant_id == rid, Order.status.in_(COUNTED))
        )
    ).one()

    orders_total, revenue_paise, orders_new, orders_completed = totals
    revenue_paise = int(revenue_paise)

    # Integer division: the average is paise, and paise are indivisible.
    average = revenue_paise // orders_total if orders_total else 0

    top_rows = (
        await db.execute(
            select(
                OrderItem.name,
                func.sum(OrderItem.qty).label("qty"),
                func.sum(OrderItem.qty * OrderItem.price_paise).label("revenue"),
            )
            .join(Order, Order.id == OrderItem.order_id)
            .where(Order.restaurant_id == rid, Order.status.in_(COUNTED))
            .group_by(OrderItem.name)
            .order_by(func.sum(OrderItem.qty).desc())
            .limit(5)
        )
    ).all()

    return AnalyticsSummary(
        orders_total=orders_total,
        orders_new=orders_new,
        orders_completed=orders_completed,
        revenue_paise=revenue_paise,
        average_order_paise=average,
        top_items=[
            TopItem(name=r.name, qty=int(r.qty), revenue_paise=int(r.revenue))
            for r in top_rows
        ],
    )
