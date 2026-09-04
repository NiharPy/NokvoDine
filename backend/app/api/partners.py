"""A kitchen asking to join the network, and staff working the list.

⚠️ NOT `/api/partners`, AND THE NAME IS LOAD-BEARING. `partner` already means
something else in this codebase and it is not a restaurant: `delivery_partners`
are a kitchen's own riders, `/api/delivery/partner` is a courier account, and
`/api/admin/restaurants/{id}/partners` is Pidge. A fifth meaning on the same
word would be read wrong by whoever arrives next. The public form posts to
`/api/join`; the staff list is `/api/admin/leads`, beside the rest of the
cross-tenant staff surface.

TWO ROUTERS IN ONE MODULE, AND THE SPLIT IS THE POINT. `public_router` is open
to the internet and may only ever create a lead; `router` is behind
`require_superadmin` and is the only way to read one back. They are separate
`APIRouter`s rather than one router with per-route guards because a guard
declared per route is opt-in, and the failure mode of forgetting it here is
publishing every restaurant owner's phone number — `app/api/admin.py:115` makes
the same argument for the same reason.

WHY THE WRITE SURFACE IS PUBLIC AT ALL. The audience is a restaurant owner who
has never heard of us, reading a marketing page. There is nobody to
authenticate: an account they do not have is the thing they are applying for.
`app/api/discovery.py` reasons the same way about diners and reaches the same
answer, and the brakes are the same shape — bounded fields
(`app/schemas/partner.py`), a per-address rate limit, and a global ceiling so
one afternoon of abuse cannot fill the table.

⚠️ NOTHING HERE SENDS A MESSAGE. A lead does not trigger a WhatsApp template, an
email, or a notification, because none of those exist for this surface and a
half-built one would be worse than none: the form's own success state already
tells the owner what happens next, and a rep reads the list. When a sender
exists, it belongs behind `create` in one place, not sprinkled at the call site.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.admin import require_superadmin
from app.core.audit import record
from app.core.db import get_session
from app.core.ratelimit import Ceiling, SlidingWindow, limiter
from app.models.partner_lead import LeadStatus, PartnerLead
from app.models.user import User
from app.schemas.partner import (
    ApplyIn,
    ApplyOut,
    DAILY_ORDER_BANDS,
    LeadOut,
    LeadPage,
    LeadPatch,
    OptionsOut,
)

log = logging.getLogger("nokvo.api.partners")

SessionDep = Annotated[AsyncSession, Depends(get_session)]

#: Per address. A real owner submits once, twice if they mistyped their number.
#: Three in a minute is already somebody testing the form, and the fourth is
#: nothing this table wants.
_APPLY_LIMIT = SlidingWindow(limit=3, window=60.0)

#: And a shared budget on top, because the per-address limit only binds an
#: address that stays the same. `app/core/ratelimit.py:limiter` checks this
#: second and only for requests the per-client limit already allowed, so one
#: abuser cannot spend the ceiling faster than their own window lets them.
#:
#: Sixty an hour is far above any plausible real volume — the network is being
#: built one kitchen at a time — and far below what would make the table
#: unreadable by the time anyone noticed.
_APPLY_CEILING = Ceiling(limit=60, window=3600.0)

#: How long a second submission from the same number counts as the same
#: submission rather than a new one. See `apply` below.
DUPLICATE_WINDOW = timedelta(hours=24)


# --------------------------------------------------------------------- public

public_router = APIRouter(prefix="/api/join", tags=["join"])


@public_router.get("/options", response_model=OptionsOut)
async def options() -> OptionsOut:
    """The vocabulary the form's select renders from.

    Served rather than hardcoded in the page so that the list the form offers
    and the list the schema accepts cannot drift into a 422 that only shows up
    on the one option nobody tested.
    """
    return OptionsOut(daily_orders=list(DAILY_ORDER_BANDS))


@public_router.post(
    "",
    response_model=ApplyOut,
    status_code=status.HTTP_202_ACCEPTED,
    dependencies=[Depends(limiter(_APPLY_LIMIT, "applications", _APPLY_CEILING))],
)
async def apply(body: ApplyIn, db: SessionDep) -> ApplyOut:
    """Record a kitchen's interest. 202, because nothing happens synchronously.

    ⚠️ A REPEAT SUBMISSION FROM THE SAME NUMBER INSIDE `DUPLICATE_WINDOW`
    UPDATES THE EXISTING LEAD RATHER THAN CREATING A SECOND ONE, and answers
    exactly as the first did. Two reasons, and the second is the one that
    matters:

      * A double-tapped button, a page reloaded on a bad connection and a form
        resubmitted because the owner was not sure it went through are all the
        same kitchen, and a rep calling the same person twice is the visible
        cost of pretending otherwise.
      * The answer must not reveal which case it was. `received: true` either
        way means this endpoint cannot be used to ask "is this number already
        in your database" — which, on an unauthenticated surface, is the
        difference between a form and a lookup table of restaurant owners.

    Past the window it IS a new lead. Somebody coming back a month later has
    something new to say, and the older row is the record of the first attempt.

    ⚠️ THE UPDATE OVERWRITES WHAT THE OWNER TYPED AND NEVER TOUCHES `status` OR
    `rep_notes`. A rep may already have picked this lead up and written on it;
    resetting it to `new` because the owner resubmitted would drop it back into
    an inbox somebody has already emptied.
    """
    since = datetime.now(UTC) - DUPLICATE_WINDOW

    try:
        existing = (
            await db.execute(
                select(PartnerLead)
                .where(PartnerLead.phone == body.phone)
                .where(PartnerLead.created_at >= since)
                .order_by(PartnerLead.created_at.desc())
                .limit(1)
            )
        ).scalar_one_or_none()

        if existing is not None:
            existing.restaurant_name = body.restaurant_name
            existing.owner_name = body.owner_name
            existing.area = body.area
            existing.cuisine = body.cuisine
            existing.daily_orders = body.daily_orders
            existing.notes = body.notes
            await db.commit()
            log.info("partner lead %s resubmitted", existing.id)
            return ApplyOut()

        lead = PartnerLead(
            restaurant_name=body.restaurant_name,
            owner_name=body.owner_name,
            phone=body.phone,
            area=body.area,
            cuisine=body.cuisine,
            daily_orders=body.daily_orders,
            notes=body.notes,
        )
        db.add(lead)
        await db.commit()
    except SQLAlchemyError:
        await db.rollback()
        # ⚠️ LOGGED WITHOUT THE BODY. The row that failed to write is somebody's
        # name and phone number, and a log line is the one place they would then
        # exist unprotected.
        log.exception("partner lead could not be stored")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "We could not record that just now. Please try again in a minute.",
        ) from None

    log.info("partner lead %s recorded from %s", lead.id, lead.area)
    return ApplyOut()


# ---------------------------------------------------------------------- staff

router = APIRouter(
    prefix="/api/admin/leads",
    tags=["leads"],
    dependencies=[Depends(require_superadmin)],
)


@router.get("", response_model=LeadPage)
async def list_leads(
    db: SessionDep,
    lead_status: Annotated[LeadStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> LeadPage:
    """Newest first, optionally one status at a time.

    The counts are of every lead regardless of the filter — a header that
    reported the filter back to itself would always read "50 new" on the new
    tab and tell a rep nothing.
    """
    rows = select(PartnerLead).order_by(PartnerLead.created_at.desc())
    if lead_status is not None:
        rows = rows.where(PartnerLead.status == lead_status)

    leads = (await db.execute(rows.limit(limit).offset(offset))).scalars().all()

    counts = (
        await db.execute(
            select(PartnerLead.status, func.count(PartnerLead.id)).group_by(
                PartnerLead.status
            )
        )
    ).all()
    by_status = {s.value if hasattr(s, "value") else str(s): n for s, n in counts}

    return LeadPage(
        leads=[LeadOut.model_validate(lead) for lead in leads],
        total=sum(by_status.values()),
        by_status=by_status,
    )


@router.patch("/{lead_id}", response_model=LeadOut)
async def update_lead(
    lead_id: int,
    body: LeadPatch,
    db: SessionDep,
    actor: Annotated[User, Depends(require_superadmin)],
) -> LeadOut:
    """Move a lead along, or write on it. Audited, like every staff mutation.

    ⚠️ `exclude_unset`, NOT `exclude_none`. A rep clearing their own note sends
    `rep_notes: null` and means it; a rep changing only the status does not
    send the field at all. Treating those the same would make the note
    impossible to erase.
    """
    lead = await db.get(PartnerLead, lead_id)
    if lead is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such lead.")

    changes = body.model_dump(exclude_unset=True)
    if not changes:
        return LeadOut.model_validate(lead)

    for field, value in changes.items():
        setattr(lead, field, value)

    record(
        db,
        actor=actor,
        action="partner_lead.update",
        target_type="partner_lead",
        target_id=lead.id,
        # The status transition, never the owner's own words — the audit log is
        # read during incidents by people who have no business reading a
        # kitchen's private note about their landlord.
        detail={"status": lead.status.value, "fields": sorted(changes)},
    )

    await db.commit()
    await db.refresh(lead)
    return LeadOut.model_validate(lead)
