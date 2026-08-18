"""Order request/response models. Money is integer paise throughout."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.order import OrderStatus


class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    price_paise: int
    qty: int
    spice: str | None
    line_total_paise: int


class OrderOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    code: str
    diner_wa_id: str
    diner_name: str | None
    status: OrderStatus
    subtotal_paise: int
    tax_paise: int
    delivery_paise: int
    total_paise: int
    is_demo: bool
    created_at: datetime
    completed_at: datetime | None
    items: list[OrderItemOut]


class OrderStatusUpdate(BaseModel):
    status: OrderStatus


class TopItem(BaseModel):
    name: str
    qty: int
    revenue_paise: int


class AnalyticsSummary(BaseModel):
    orders_total: int
    orders_new: int
    orders_completed: int
    revenue_paise: int
    average_order_paise: int
    top_items: list[TopItem]
