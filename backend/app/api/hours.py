"""`/api/hours` — the kitchen's clock: when it takes orders, and how long it takes.

⚠️ **THE PATH IS NARROWER THAN THE SCOPE, AND RENAMING A LIVE ROUTE WAS THE
WORSE OPTION.** §206 shipped this as opening hours; §207 added prep time, which
is not an opening hour. A third router for one integer would be a third place to
look for "what time does this kitchen work to", and repointing a deployed path
costs a frontend change for a name. The two settings belong together because
they are the same question to the person setting them — when can a diner get
food — and because both are quoted to a diner and both are audited.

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

⚠️ **AND BEFORE THIS ROUTE THERE WAS NO WAY FOR AN OWNER TO CHANGE EITHER AT
ALL.** Onboarding asked once, on a rep's laptop, and `PATCH
/api/admin/restaurants/{id}` is staff-only — so a kitchen that started closing
an hour earlier, or got faster, had to ask NOKVO. The sales runbook has been
telling reps that Settings covers "hours, prep time, bank details" since it was
written; as of §207 all three are finally true.

⚠️ **PREP TIME IS NOT ONLY A SENTENCE — IT BOOKS A COURIER.**
`app/couriers.py` asks for a pickup at `now + prep_time_minutes`,
`delivery/dispatcher.py` computes `ready_at` from it and `delivery/pricing.py`
quotes against it. So a number changed here moves when a rider is asked to
arrive, not just what a diner is told, which is why it is audited beside the
hours rather than treated as a cosmetic default.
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


def _prep(restaurant: Restaurant) -> int:
    """This kitchen's turnaround, with the pre-default NULL answered.

    ⚠️ **ONE READER, BECAUSE THE OBVIOUS SPELLING IS WRONG.** `or 30` is what
    this wants to be and it maps a legitimate ZERO onto thirty — see `_out`.
    Written once so the mistake cannot be made twice in one file.
    """
    return 30 if restaurant.prep_time_minutes is None else restaurant.prep_time_minutes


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
        # ⚠️ **`is None`, NEVER `or 30`, AND A TEST CAUGHT ME WRITING THE
        # SECOND.** The column is non-nullable with a default of 30, but a row
        # written before that default existed can still hold NULL, so a
        # fallback is needed. `or 30` supplies it for NULL *and for zero* —
        # and zero is a real answer here: a counter that hands food over
        # instantly. The kitchen would have been quietly told it takes half an
        # hour. `couriers.py`'s `or 0` is safe only because its fallback and
        # the falsy value coincide.
        prep_time_minutes=_prep(restaurant),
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
    """Change when the kitchen takes orders, and how long it takes.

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
    before = (restaurant.opens_at, restaurant.closes_at, _prep(restaurant))
    after = (body.opens_at, body.closes_at, body.prep_time_minutes)

    if before != after:
        restaurant.opens_at = body.opens_at
        restaurant.closes_at = body.closes_at
        restaurant.prep_time_minutes = body.prep_time_minutes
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
                # ⚠️ RECORDED EVEN WHEN ONLY THE HOURS MOVED, because the row
                # has to answer "what was this kitchen's turnaround when
                # somebody changed its hours" — a courier ETA is computed from
                # it, and the two are read together during an incident.
                "prep_time_minutes": {"from": before[2], "to": after[2]},
                # What the diner will now be told, so the row answers "what did
                # the greeting say after this" without rebuilding the sentence.
                "hours": restaurant.hours,
            },
        )
        log.info(
            "restaurant %s hours now %s, prep %s minutes",
            restaurant.id,
            restaurant.hours or "unset",
            restaurant.prep_time_minutes,
        )
        await db.commit()

    return _out(restaurant)
