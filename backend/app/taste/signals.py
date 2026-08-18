"""Enqueueing preference signals — the write side of the log.

Producers call these inside a transaction they are ALREADY committing, so a
signal is durable exactly when the thing it describes is. `place_order()` writes
order + items + outbox event + signal as one unit: there is no ordering in which
an order exists without its signal, or a signal exists for an order that rolled
back.

Deliberately not a service class. Every function here adds one row and returns;
giving it a lifecycle would imply it owns something, and it does not.

Nothing in this module can fail loudly enough to matter. A preference signal is
a nice-to-have downstream of a real transaction, so `safe_enqueue` swallows its
own errors — the alternative is a diner's order failing because a
personalisation feature had a bad day, which is precisely the trade the outbox
architecture exists to refuse.
"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.order import Order
from app.models.taste import PreferenceSignal

log = logging.getLogger("nokvo.taste.signals")

ORDER_PLACED = "signal.order_placed"
CART_ADDED = "signal.cart_added"
CART_REMOVED = "signal.cart_removed"
STATED_PREFERENCE = "signal.stated_preference"
STATED_AVERSION = "signal.stated_aversion"


def for_order(order: Order, menu_item_ids: list[int]) -> PreferenceSignal:
    """The strongest signal there is: what someone actually paid for.

    Carries only menu item ids and quantities. No total, no code, no dish name —
    the projector resolves ids against `menu_item_taste_edges`, and keeping the
    payload minimal means the retained log holds less about a person than the
    order row it came from.
    """
    return PreferenceSignal(
        event_type=ORDER_PLACED,
        diner_wa_id=order.diner_wa_id,
        restaurant_id=order.restaurant_id,
        occurred_at=order.created_at,
        payload={
            "menu_item_ids": [i for i in menu_item_ids if i],
            "item_count": len(menu_item_ids),
        },
    )


def for_cart_change(
    *, diner_wa_id: str, restaurant_id: int, menu_item_ids: list[int], added: bool
) -> PreferenceSignal:
    """A cart edit. Weak evidence — carts get edited for price and portion as
    often as for taste — which is why `SOURCE_WEIGHTS` scores it at 0.3."""
    return PreferenceSignal(
        event_type=CART_ADDED if added else CART_REMOVED,
        diner_wa_id=diner_wa_id,
        restaurant_id=restaurant_id,
        payload={"menu_item_ids": [i for i in menu_item_ids if i]},
    )


def for_statement(
    *,
    diner_wa_id: str,
    restaurant_id: int,
    message: str,
    language: str = "en",
    nodes: list[dict] | None = None,
) -> PreferenceSignal:
    """Something the diner said about their own tastes.

    The raw message is retained so the extractor can be re-run when it improves
    — the same reason the router keeps its benchmark set rather than only its
    scores. `nodes` lets a deterministic caller skip the extractor entirely.
    """
    return PreferenceSignal(
        event_type=STATED_PREFERENCE,
        diner_wa_id=diner_wa_id,
        restaurant_id=restaurant_id,
        payload={
            "message": message[:1000],
            "language": language,
            **({"nodes": nodes} if nodes else {}),
        },
    )


def safe_enqueue(db: AsyncSession, signal: PreferenceSignal | None) -> bool:
    """Add a signal to the session, never raising.

    The caller is in the middle of something that matters more than this. A
    malformed signal must not be able to roll back an order.
    """
    if signal is None:
        return False
    try:
        db.add(signal)
        return True
    except Exception:  # noqa: BLE001
        log.exception("could not enqueue preference signal; continuing")
        return False
