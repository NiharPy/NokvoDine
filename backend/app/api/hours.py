"""`/api/hours` — when this kitchen takes orders.

Its own router rather than a field on the delivery settings, for the reason
`app/api/pricing.py` gives about the fee: opening hours are not a delivery
setting, and `/api/delivery` is documented as "a restaurant's own delivery
setup". Tenant-scoped through `app/core/tenancy.py`, never from a body or query
parameter — the rule `app/api/whatsapp.py` states and
`tests/api/test_route_authz.py` enforces on the assembled app.

⚠️ **THIS WRITES THREE COLUMNS FROM TWO INPUTS, AND THAT IS THE WHOLE POINT.**
`opens_at`/`closes_at` are what `admission.is_open_at` enforces; `hours` is the
sentence `render._hours` puts in the greeting, and nothing can read it back.
Setting the times without rebuilding the sentence leaves a kitchen advertising
hours it no longer keeps — so `admission.sentence_for` is called here and the
sentence is not accepted from the caller.

⚠️ **AND BEFORE THIS ROUTE THERE WAS NO WAY FOR AN OWNER TO CHANGE THEM AT
ALL.** Onboarding asked once, on a rep's laptop, and `PATCH
/api/admin/restaurants/{id}` is staff-only — so a kitchen that started closing
an hour earlier had to ask NOKVO. The sales runbook has been telling reps that
Settings covers "hours, prep time, bank details" since it was written; two
thirds of that was true.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import CurrentUser
from app.core.audit import record
from app.core.db import get_session
from app.core.tenancy import RestaurantId
from app.models.restaurant import Restaurant
from app.orders import admission
from app.schemas.hours import HoursIn, HoursOut

log = logging.getLogger("nokvo.api.hours")
router = APIRouter(prefix="/api/hours", tags=["hours"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def _restaurant(db: AsyncSession, restaurant_id: int) -> Restaurant:
    restaurant = await db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "restaurant not found")
    return restaurant


def _out(restaurant: Restaurant) -> HoursOut:
    # ⚠️ ASKED OF `admission`, NOT RECOMPUTED HERE. `local_now` resolves the
    # kitchen's own timezone and `is_open_at` handles the overnight window that
    # `opens <= now <= closes` gets wrong — a console that re-derived either
    # would be a second answer to "are we open", and the one a diner does not
    # get.
    now = admission.local_now(restaurant.timezone or "Asia/Kolkata")
    return HoursOut(
        opens_at=restaurant.opens_at,
        closes_at=restaurant.closes_at,
        hours=restaurant.hours,
        open_now=admission.is_open_at(
            now.time(), restaurant.opens_at, restaurant.closes_at
        ),
        timezone=restaurant.timezone or "Asia/Kolkata",
    )


@router.get("", response_model=HoursOut)
async def get_hours(restaurant_id: RestaurantId, db: SessionDep) -> HoursOut:
    return _out(await _restaurant(db, restaurant_id))


@router.patch("", response_model=HoursOut)
async def update_hours(
    body: HoursIn,
    restaurant_id: RestaurantId,
    db: SessionDep,
    actor: CurrentUser,
) -> HoursOut:
    """Change when the kitchen takes orders.

    ⚠️ **AUDITED, BECAUSE IT DECIDES WHETHER A DINER CAN ORDER AT ALL.** Narrowing
    the window refuses every order outside it — `admission.check` is what a diner
    meets — and widening it accepts orders at an hour nobody is in the kitchen.
    Either direction is a question somebody may later ask "who did that, and
    when" about, which is `pricing.py`'s argument for the same treatment.

    ⚠️ **CLEARING BOTH MEANS ALWAYS OPEN, NOT CLOSED.** `is_open_at` returns True
    on NULLs — "every restaurant row that exists today has NULLs here, and this
    feature must not retroactively close any of them" — so an owner emptying the
    form gets a kitchen that never refuses on time. That is the honest reading of
    "I have not told you my hours", and the console says so above the fields.

    Idempotent: sending the values it already has writes no audit row.
    """
    restaurant = await _restaurant(db, restaurant_id)
    before = (restaurant.opens_at, restaurant.closes_at)
    after = (body.opens_at, body.closes_at)

    if before != after:
        restaurant.opens_at = body.opens_at
        restaurant.closes_at = body.closes_at
        # ⚠️ THE SENTENCE IS REBUILT, NEVER CARRIED OVER. This is the only write
        # path that keeps the diner-facing line and the enforced window in step.
        restaurant.hours = admission.sentence_for(body.opens_at, body.closes_at)
        record(
            db,
            actor=actor,
            action="restaurant.hours_changed",
            target_type="restaurant",
            target_id=restaurant.id,
            detail={
                "opens_at": {
                    "from": before[0].isoformat() if before[0] else None,
                    "to": after[0].isoformat() if after[0] else None,
                },
                "closes_at": {
                    "from": before[1].isoformat() if before[1] else None,
                    "to": after[1].isoformat() if after[1] else None,
                },
                # What the diner will now be told, so the row answers "what did
                # the greeting say after this" without rebuilding the sentence.
                "hours": restaurant.hours,
            },
        )
        log.info(
            "restaurant %s hours now %s", restaurant.id, restaurant.hours or "unset"
        )
        await db.commit()

    return _out(restaurant)
