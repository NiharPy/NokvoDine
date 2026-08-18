"""Order event definitions — the contract consumers depend on.

Each builder returns the kwargs for an `OutboxEvent`, so a domain method reads
`OutboxEvent(**order_placed(order, items))` and the event shape lives here
rather than being assembled inline at each call site. One place to look when
asking "what does an order.placed contain?", and one place to change when it
gains a field.

**Everything here is a public contract.** Once a consumer exists, removing or
retyping a payload field breaks it silently. Additive changes are safe at the
same `SCHEMA_VERSION`; anything else takes a new version, and both are emitted
until consumers have moved.

Money stays **integer paise**, matching the database and every other layer. A
consumer that divides by 100 to display rupees is doing presentation; nothing in
the pipeline should ever see a float.
"""

from __future__ import annotations

from app.models.order import Order, OrderItem

SCHEMA_VERSION = 1

EVENT_ORDER_PLACED = "order.placed"
EVENT_ORDER_STATUS_CHANGED = "order.status_changed"
EVENT_ORDER_CANCELLED = "order.cancelled"

AGGREGATE = "order"


def _line(item: OrderItem) -> dict:
    return {
        "menu_item_id": item.menu_item_id,
        "name": item.name,
        "unit_price_paise": item.price_paise,
        "quantity": item.qty,
        "line_total_paise": item.price_paise * item.qty,
        "spice": item.spice,
    }


def _base(order: Order, event_type: str) -> dict:
    return {
        "event_type": event_type,
        "schema_version": SCHEMA_VERSION,
        "restaurant_id": order.restaurant_id,
        "aggregate_type": AGGREGATE,
        # The ND###### the diner was quoted, not the surrogate id — it is the
        # identifier a human will use when they ring the restaurant.
        "aggregate_id": order.code,
    }


def order_placed(order: Order, items: list[OrderItem]) -> dict:
    """A new order the kitchen must cook. The event that matters most."""
    return {
        **_base(order, EVENT_ORDER_PLACED),
        "payload": {
            "order_code": order.code,
            "status": order.status.value,
            "diner_wa_id": order.diner_wa_id,
            "diner_name": order.diner_name,
            "subtotal_paise": order.subtotal_paise,
            "tax_paise": order.tax_paise,
            "delivery_paise": order.delivery_paise,
            "total_paise": order.total_paise,
            "item_count": sum(i.qty for i in items),
            "items": [_line(i) for i in items],
        },
    }


def order_status_changed(order: Order, previous: object) -> dict:
    """Both states travel, so a consumer that missed an earlier event can still
    reconcile rather than having to assume what it came from."""
    return {
        **_base(order, EVENT_ORDER_STATUS_CHANGED),
        "payload": {
            "order_code": order.code,
            "status": order.status.value,
            "previous_status": getattr(previous, "value", str(previous)),
            "total_paise": order.total_paise,
        },
    }


def order_cancelled(order: Order) -> dict:
    """Distinct from a status change to `cancelled`.

    A consumer that only cares about cancellations — refunds, notifying the
    kitchen to stop — should not have to subscribe to every status change and
    filter. The status change is also emitted for anything tracking the
    lifecycle generally.
    """
    return {
        **_base(order, EVENT_ORDER_CANCELLED),
        "payload": {
            "order_code": order.code,
            "status": order.status.value,
            "total_paise": order.total_paise,
            "diner_wa_id": order.diner_wa_id,
        },
    }
