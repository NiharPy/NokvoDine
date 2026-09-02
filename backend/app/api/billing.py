"""Subscription billing: the mandate link, and Razorpay's webhook.

⚠️ THE WEBHOOK IS THE ONLY THING HERE THAT MOVES A STATUS. Two credentials
guard it — a high-entropy path token and the body signature over the RAW bytes —
exactly as the wallet webhook does, and for a stronger reason: this one decides
whether a restaurant is paid up.
"""

from __future__ import annotations

import logging
import secrets as _secrets
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import service, subscriptions as api
from app.core.admin import SuperAdmin
from app.core.config import settings
from app.core.db import as_utc, get_session
from app.models import Restaurant, Subscription
from app.wallet import razorpay

log = logging.getLogger("nokvo.billing")

SessionDep = Annotated[AsyncSession, Depends(get_session)]

router = APIRouter(prefix="/api/admin", tags=["billing"])
hooks = APIRouter(prefix="/api/webhooks/billing", tags=["webhooks"])


class SubscriptionOut(BaseModel):
    plan_code: str
    status: str
    term_months: int
    charges_collected: int
    last_charge_at: str | None = None
    #: Where the OWNER approves the mandate. Null until Razorpay has been asked.
    mandate_url: str | None = None


@router.get(
    "/restaurants/{restaurant_id}/subscription", response_model=SubscriptionOut
)
async def show(
    restaurant_id: int, db: SessionDep, actor: SuperAdmin
) -> SubscriptionOut:
    row = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == restaurant_id)
    )
    if row is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "This restaurant has no subscription."
        )
    charged = as_utc(row.last_charge_at)
    return SubscriptionOut(
        plan_code=row.plan_code,
        status=row.status.value,
        term_months=row.term_months,
        charges_collected=row.charges_collected,
        last_charge_at=charged.isoformat() if charged else None,
        mandate_url=row.razorpay_short_url,
    )


@router.post(
    "/restaurants/{restaurant_id}/subscription/mandate",
    response_model=SubscriptionOut,
)
async def mandate(
    restaurant_id: int, db: SessionDep, actor: SuperAdmin
) -> SubscriptionOut:
    """Ask Razorpay for the link the OWNER approves on their own phone.

    ⚠️ SEPARATE FROM ONBOARDING, DELIBERATELY. Creating the restaurant must be
    atomic; calling somebody else's API is a network operation that can fail for
    a week without anybody being at fault. So onboarding writes the subscription
    in `pending_mandate` and this is called afterwards — a Razorpay outage delays
    a mandate rather than stopping a kitchen from opening.
    """
    row = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == restaurant_id)
    )
    if row is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "This restaurant has no subscription."
        )

    if row.razorpay_short_url:
        # Already asked. Re-creating would leave two live mandates, and
        # cancelling one would then cancel nothing.
        return await show(restaurant_id, db, actor)

    restaurant = await db.get(Restaurant, restaurant_id)
    try:
        await service.start(
            db, row, notify_phone=restaurant.owner_phone if restaurant else None
        )
    except api.RazorpayError as exc:
        # Razorpay's own words: they are addressed to whoever has to fix it.
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from None

    return await show(restaurant_id, db, actor)


@hooks.post("/{path_token}")
async def razorpay_webhook(
    path_token: str,
    request: Request,
    x_razorpay_signature: Annotated[str | None, Header()] = None,
    db: AsyncSession = Depends(get_session),
) -> PlainTextResponse:
    """Razorpay telling us what happened to a standing instruction.

    ⚠️ ALWAYS 200, EVEN FOR AN EVENT WE IGNORE. Razorpay retries anything it is
    told failed, so answering an error for an event this deployment does not
    handle — or for a subscription id belonging to the other environment sharing
    this endpoint — produces a permanent retry loop over somebody else's data.
    Refusing is for a BAD CREDENTIAL, which is a different thing entirely.
    """
    if not settings.delivery_callback_token:
        log.error("delivery_callback_token is unset; refusing billing webhook")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "webhook is not configured"
        )

    if not _secrets.compare_digest(path_token, settings.delivery_callback_token):
        log.warning("rejected billing webhook: bad path token")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "bad token")

    # ⚠️ THE RAW BODY, NOT A RE-SERIALISED DICT. `json.dumps(json.loads(x))` is
    # not `x` — key order, spacing and unicode escaping all move — and a
    # signature over the round trip fails for reasons invisible in a log.
    raw = await request.body()
    if not razorpay.verify(raw, x_razorpay_signature):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "bad signature")

    import json

    try:
        payload = json.loads(raw or b"{}")
    except ValueError:
        log.warning("billing webhook: body was not JSON")
        return PlainTextResponse("ok")

    parsed = api.read_event(payload)
    if parsed is None:
        return PlainTextResponse("ok")

    event, entity = parsed
    await service.apply_event(db, event, entity)
    return PlainTextResponse("ok")
