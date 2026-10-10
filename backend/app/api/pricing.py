"""`/api/pricing` — who pays NOKVO's per-order fee.

A restaurant may either pass the fee to the diner (the default, and what the
pricing sheet promises) or bear it themselves, in which case **the diner is
never shown it and never charged it**. See
`app/models/restaurant.py:fee_borne_by_restaurant` for what that means to the
money, and `app/cart/service.py:CartTotals` for why the settlement arithmetic
needed no change.

Its own router rather than a field on the delivery settings: the fee is not a
delivery setting, and `/api/delivery` is documented as "a restaurant's own
delivery setup". Tenant-scoped through `app/core/tenancy.py`, never from a body
or query parameter — the rule `app/api/whatsapp.py` states and
`tests/api/test_route_authz.py` enforces on the assembled app.

⚠️ **THE FEE AMOUNTS ARE NOT SETTABLE HERE.** Both are terms in a signed
agreement; a route that accepted one would let a restaurant choose what NOKVO
earns. They are returned so the console can render the figures without keeping
its own copies.

⚠️ **AND THERE ARE TWO OF THEM SINCE §187** — ₹7.50 on a delivery, ₹5 on a
collection. The switch below is still one field, because who pays is one
question for the whole kitchen: a restaurant does not get to bear the fee on
collections and pass it on deliveries. Which figure applies to an order is
decided by that order's own fulfilment mode, in `app/cart/service.py`, and never
here.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import CurrentUser
from app.cart.service import (
    DELIVERY_PLATFORM_FEE_PAISE,
    DINE_IN_FEE_FROM_PAISE,
    DINE_IN_PLATFORM_FEE_PAISE,
    TAKEAWAY_PLATFORM_FEE_PAISE,
)
from app.core.audit import record
from app.core.db import get_session
from app.core.tenancy import RestaurantId
from app.models.restaurant import Restaurant
from app.schemas.pricing import PricingIn, PricingOut

log = logging.getLogger("nokvo.api.pricing")
router = APIRouter(prefix="/api/pricing", tags=["pricing"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def _restaurant(db: AsyncSession, restaurant_id: int) -> Restaurant:
    restaurant = await db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "restaurant not found")
    return restaurant


def _out(restaurant: Restaurant) -> PricingOut:
    return PricingOut(
        fee_borne_by_restaurant=bool(restaurant.fee_borne_by_restaurant),
        delivery_platform_fee_paise=DELIVERY_PLATFORM_FEE_PAISE,
        takeaway_platform_fee_paise=TAKEAWAY_PLATFORM_FEE_PAISE,
        dine_in_platform_fee_paise=DINE_IN_PLATFORM_FEE_PAISE,
        dine_in_fee_from_paise=DINE_IN_FEE_FROM_PAISE,
        dine_in_enabled=bool(restaurant.dine_in_enabled),
    )


@router.get("", response_model=PricingOut)
async def get_pricing(restaurant_id: RestaurantId, db: SessionDep) -> PricingOut:
    return _out(await _restaurant(db, restaurant_id))


@router.patch("", response_model=PricingOut)
async def update_pricing(
    body: PricingIn,
    restaurant_id: RestaurantId,
    db: SessionDep,
    actor: CurrentUser,
) -> PricingOut:
    """Move the fee between the diner and the kitchen.

    ⚠️ **AUDITED, BECAUSE IT CHANGES WHAT EVERY SUBSEQUENT ORDER PAYS OUT.**
    Switching this on costs the restaurant the fee on every order it takes and
    switching it off adds the fee to every diner's bill — either direction is a
    question somebody may later ask "who did that, and when" about, and
    `admin_audit_log` is the only place with an answer. Same treatment as a
    settlement account change.

    ⚠️ **AND IT APPLIES TO FUTURE ORDERS ONLY.** Every order already placed
    froze the answer onto its own row at placement, so nothing here can restate
    a bill somebody has already paid — see `app/models/order.py`.

    Idempotent: sending the value it already has writes no audit row, because
    nothing happened.
    """
    restaurant = await _restaurant(db, restaurant_id)
    before = bool(restaurant.fee_borne_by_restaurant)

    if before != body.fee_borne_by_restaurant:
        restaurant.fee_borne_by_restaurant = body.fee_borne_by_restaurant
        record(
            db,
            actor=actor,
            action="restaurant.fee_bearer_changed",
            target_type="restaurant",
            target_id=restaurant.id,
            detail={
                "fee_borne_by_restaurant": {
                    "from": before,
                    "to": body.fee_borne_by_restaurant,
                },
                # Both figures, because the row has to say what the fee WAS
                # when somebody moved it. "Who moved ₹7.50 an order" stops
                # being answerable the day either number changes.
                "delivery_platform_fee_paise": DELIVERY_PLATFORM_FEE_PAISE,
                "takeaway_platform_fee_paise": TAKEAWAY_PLATFORM_FEE_PAISE,
            },
        )
        log.info(
            "restaurant %s now %s NOKVO's fee",
            restaurant.id,
            "bears" if body.fee_borne_by_restaurant else "passes on",
        )
        await db.commit()

    return _out(restaurant)
