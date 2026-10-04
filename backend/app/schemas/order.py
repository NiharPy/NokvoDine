"""Order request/response models. Money is integer paise throughout."""

from datetime import datetime

from pydantic import BaseModel, ConfigDict

from app.models.delivery import DeliveryStatus
from app.models.self_delivery import RunStatus
from app.models.order import (
    CancelledBy,
    FulfilmentMode,
    OrderStatus,
    RejectionReason,
)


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


class RunOut(BaseModel):
    """The restaurant's OWN rider on this order, for the console.

    ⚠️ NOT `DeliveryOut`, AND THE TWO ARE NEVER BOTH SET. README §56's invariant
    is that a self-delivery order writes no `deliveries` row at all — nobody is
    quoted, nobody is booked. A console field that could hold either would
    invite a component that renders "the delivery" without knowing which of two
    completely different things it is looking at.

    THE LINK IS NOT IN HERE. Only its HMAC is stored, so there is nothing to
    return — `POST /api/orders/{id}/rider-link` mints a fresh one and hands it
    over exactly once. A field called `url` that was sometimes null and
    sometimes stale would be worse than its absence.
    """

    model_config = ConfigDict(from_attributes=True)

    status: RunStatus
    partner_name: str | None = None
    partner_phone: str | None = None

    #: ⚠️ THE RIDER'S POSITION IS DELIBERATELY NOT HERE. The board lists up to
    #: two hundred orders, and a trail is roughly forty rows per delivery — so
    #: eager-loading pings to render one dot per card would fetch thousands of
    #: rows to draw a handful. The live position is served per order, by
    #: `GET /api/track/order/{token}`, which is the page that actually draws a
    #: map.
    started_at: datetime | None = None
    delivered_at: datetime | None = None

    #: Whether the link actually reached the rider's phone — or rather, whether
    #: Graph accepted it, which is not the same thing and is why
    #: `app/models/login_code.py` keeps the two apart. Null means nobody has
    #: been messaged yet.
    notified_at: datetime | None = None
    #: Why the restaurant is looking at a rider who was never told. Shown
    #: verbatim: "SELF_DELIVERY_TEMPLATE is unset" is an instruction.
    last_error: str | None = None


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

    #: Delivery or takeaway. ⚠️ THE CONSOLE CANNOT WORK THIS OUT FROM THE
    #: ADDRESS. A delivery nobody could geocode also arrives with
    #: `delivery_address_text` null, and a board that read the absence as
    #: "collection" would hide the rider controls on an order that needs one.
    fulfilment_mode: FulfilmentMode = FulfilmentMode.delivery

    #: Which table this round came from, on dine-in (§190). ⚠️ **THE LABEL, NOT
    #: ONLY THE ID**, because the board shows it to a person: "Table 7" is what
    #: a waiter carries a plate to, and an id would make the console join
    #: through two tables to render one badge.
    #:
    #: Null on every delivery and collection order, which is every order placed
    #: before §190.
    table_label: str | None = None
    #: The sitting, so the board can group a table's rounds together and offer
    #: "Close table" from the order it is looking at.
    table_sitting_id: int | None = None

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

    #: The restaurant's own rider, when this restaurant carries its own orders.
    #: Mutually exclusive with `delivery` above — never both, often neither.
    run: RunOut | None = None

    #: How this order ended, when it ended badly. Both null on every order that
    #: is still alive, and `models/order.py` sets them together or not at all.
    #:
    #: ⚠️ **SERVED BECAUSE THE CONSOLE'S COMPLETED TAB HAS TO EXPLAIN A
    #: CANCELLATION, AND COULD NOT.** A cancelled order with neither field is a
    #: row that says only "cancelled" — which reads as though the kitchen lost
    #: it. The three answers are genuinely different things to see: the diner
    #: changed their mind, the kitchen turned it down for a stated reason, or
    #: `app/orders/sla.py` swept it because nobody ever accepted it. That last
    #: one is the row a restaurant most needs to look at, and it is the one the
    #: board gave no way of finding.
    #:
    #: ⚠️ **`cancellation_reason` IS `str`, NOT `RejectionReason`, AND TYPING IT
    #: AS THE ENUM TOOK THE WHOLE BOARD DOWN.** The column is `String(200)` and
    #: THREE writers put free text in it — `app/orders/sla.py` writes
    #: `SWEPT_UNACCEPTED` and `SWEPT_UNPAID`, and `OrderService.cancel` takes an
    #: arbitrary string. Only the console's own rejection path writes one of the
    #: five. Declared as the enum, a single auto-cancelled order failed
    #: validation and `GET /api/orders` returned 500 for EVERY order that
    #: restaurant had — the list is one response, so one unparseable row loses
    #: all of them.
    #:
    #: It passed 4279 tests because every one of them cancels the way a console
    #: does. The sweeper's own sentences only exist in production.
    #:
    #: The renderer maps the five it recognises to labels and shows anything
    #: else verbatim — the free-text values are already sentences written for a
    #: human ("restaurant did not respond in time").
    cancelled_by: CancelledBy | None = None
    cancellation_reason: str | None = None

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
