"""Order request/response models. Money is integer paise throughout."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.delivery import DeliveryStatus
from app.models.order import OrderStatus, RejectionReason


class OrderItemOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    name: str
    price_paise: int
    qty: int
    spice: str | None
    line_total_paise: int


class DeliveryOut(BaseModel):
    """The courier carrying this order, for the console.

    ⚠️ THIS IS WHERE THE TRACKING LINK LIVES, AND WHY IT IS NOT SENT TO THE
    DINER. `app/messaging/notifier.py:15-16` never attempts a message outside
    Meta's 24-hour customer-service window, and a courier is assigned hours
    after a diner last typed anything — so a free-form "here's your driver"
    message is undeliverable by design, not by accident. It needs an approved
    template, which is a Meta review cycle rather than a code change. Until
    then the restaurant reads the link off the console.

    `DeliveryStatus`, never `OrderStatus`. The console shows the two side by
    side precisely because they answer different questions: the kitchen's
    progress and the courier's.
    """

    model_config = ConfigDict(from_attributes=True)

    provider: str | None = None
    status: DeliveryStatus
    tracking_url: str | None = None
    courier_name: str | None = None
    courier_phone: str | None = None
    pickup_eta: datetime | None = None
    dropoff_eta: datetime | None = None

    #: Both fees, because the gap between them is the point: what the diner was
    #: quoted at checkout, and what the courier actually charged minutes later.
    quoted_fee_paise: int | None = None
    booked_fee_paise: int | None = None

    #: Why the restaurant is looking at a stalled delivery. Shown verbatim —
    #: "no courier would take it" is a sentence a human can act on.
    last_error: str | None = None
    attempts: int = 0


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

    # Where it goes. Null on every order placed before 2026-08-29 and on
    # anything the stdlib demo agent still places, so the console renders the
    # absence rather than assuming a string is there.
    #
    # `delivery_address_text` is the line a kitchen reads out to a rider;
    # `delivery_address` carries the structured parts when something geocoded
    # them. Coordinates are exposed because a console that can show a pin is the
    # next obvious thing to want, and they cost nothing to serve.
    delivery_address_text: str | None = None
    delivery_address: dict | None = None
    delivery_lat: float | None = None
    delivery_lng: float | None = None

    #: The current dispatch attempt, or null when there is no courier — which
    #: is every order on a restaurant that has not connected one, and the
    #: normal case today. The console renders the absence rather than an empty
    #: courier card.
    delivery: DeliveryOut | None = None

    is_demo: bool
    created_at: datetime
    completed_at: datetime | None
    items: list[OrderItemOut]


class OrderStatusUpdate(BaseModel):
    status: OrderStatus
    # Required when rejecting. A fixed list rather than free text, because the
    # reason reaches the DINER — "cancelled" alone invites a phone call, and a
    # typed-in reason invites one that should not be sent.
    reason: RejectionReason | None = None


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
