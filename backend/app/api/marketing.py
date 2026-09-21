"""The console's marketing surface: compose, price, pay, watch.

Tenant-scoped through `RestaurantId`, like `analytics.py` and `menu.py` — every
route answers for the restaurant the caller is signed in to and no other. There
is deliberately no ultraadmin variant: a campaign is a restaurant messaging its
own diners, and NOKVO reading one is a different product from NOKVO sending it.

⚠️ **NOTHING HERE SENDS ANYTHING.** The furthest a request gets is marking a
campaign payable. `app/marketing/sender.py` is the only code that talks to
WhatsApp, it runs as a loop, and that separation is what stops a slow Meta from
becoming a slow console — and a retried HTTP request from becoming a second
send.
"""

from __future__ import annotations

import logging
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

# ⚠️ **THE CASHFREE ONE, BECAUSE THIS MODULE PAYS THROUGH CASHFREE.** It used
# to import `_return_url`, which is PayU's — so a campaign paid for with
# `cashfree.create_order` handed Cashfree an address under
# `/api/webhooks/billing/payu/return/…`. That is a POST route guarded by
# `PAYU_CALLBACK_TOKEN`, and Cashfree returns the browser with a GET, so the
# owner's money moved and their browser landed on a 405. On a deployment that
# has finished the migration and unset the PayU token it was worse and quieter:
# the URL could not be built at all, so freezing a campaign answered 503 naming
# a gateway this product no longer uses.
from app.api.billing import _cashfree_return_url as billing_return_url
from app.billing import cashfree
from app.core.config import settings
from app.core.db import get_session
from app.core.tenancy import RestaurantId
from app.marketing import audience, campaigns, pricing, service
from app.marketing.templates import BY_KEY, MAX_MESSAGE
from app.models.campaign import Campaign, CampaignStatus
from app.models.marketing_template import MarketingTemplate
from app.models.restaurant import Restaurant

log = logging.getLogger("nokvo.api.marketing")

router = APIRouter(prefix="/api/marketing", tags=["marketing"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


# ------------------------------------------------------------------- shapes


class ShapeOut(BaseModel):
    key: str
    label: str
    hint: str
    prompt: str
    example: str
    #: Meta's word. Only `APPROVED` may be composed against.
    status: str
    rejection_reason: str | None = None


class ReadyOut(BaseModel):
    #: ⚠️ WHETHER THE PLAN INCLUDES MARKETING AT ALL, checked before anything
    #: else is worth showing. A composer that refuses on submit is a worse
    #: answer than a page that says what unlocks it.
    plan_allows: bool
    plan_label: str | None
    shapes: list[ShapeOut]
    #: Consented diners right now, across every segment. Zero has a specific
    #: meaning and the console says so rather than showing an empty composer.
    audience_total: int
    price_paise_each: int
    credit_paise: int


@router.get("/ready", response_model=ReadyOut)
async def ready(db: SessionDep, rid: RestaurantId) -> ReadyOut:
    """What this restaurant can send, and to how many people.

    ⚠️ THE TEMPLATE STATUSES ARE RE-READ FROM META ON THIS CALL. A template can
    be paused between one page load and the next, and the console saying
    "ready" about something Meta has stopped is how a campaign gets paid for
    and then fails.
    """
    from app.models.plan import BY_CODE
    from app.models.subscription import Subscription

    subscription = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == rid)
    )
    plan = BY_CODE.get(subscription.plan_code) if subscription else None
    plan_allows = bool(plan and plan.marketing)

    # ⚠️ NO GRAPH CALLS FOR A RESTAURANT THAT CANNOT SEND ANYWAY. Refreshing
    # template statuses costs the shared app-level quota, and a plan that does
    # not include marketing is not going to spend it usefully.
    if plan_allows:
        try:
            await service.refresh(db, rid)
        except Exception:  # noqa: BLE001 — a stale status beats a broken page
            log.exception(
                "could not refresh template statuses for restaurant %s", rid
            )

    rows = {
        row.shape_key: row
        for row in (
            await db.execute(
                select(MarketingTemplate).where(
                    MarketingTemplate.restaurant_id == rid
                )
            )
        ).scalars()
    }
    shapes = [
        ShapeOut(
            key=shape.key,
            label=shape.label,
            hint=shape.hint,
            prompt=shape.prompt,
            example=shape.example,
            status=rows[key].status if key in rows else "MISSING",
            rejection_reason=rows[key].rejection_reason if key in rows else None,
        )
        for key, shape in BY_KEY.items()
    ]
    return ReadyOut(
        plan_allows=plan_allows,
        plan_label=plan.label if plan else None,
        shapes=shapes,
        audience_total=await audience.count(db, rid, audience.Filter()),
        price_paise_each=int(settings.marketing_price_paise),
        credit_paise=await campaigns.available_credit(db, rid),
    )


# ----------------------------------------------------------------- audience


class EstimateIn(BaseModel):
    segment: audience.Segment = audience.Segment.everyone
    days: int = Field(default=30, ge=1, le=3650)
    orders: int = Field(default=3, ge=1, le=1000)
    spend_paise: int = Field(default=100_000, ge=0)
    dish: str = Field(default="", max_length=80)

    def filters(self) -> audience.Filter:
        return audience.Filter(
            segment=self.segment,
            days=self.days,
            orders=self.orders,
            spend_paise=self.spend_paise,
            dish=self.dish,
        )


class EstimateOut(BaseModel):
    recipients: int
    label: str
    price_paise_each: int
    amount_paise: int
    credit_paise: int
    payable_paise: int
    #: Why it cannot be priced, in words the owner can act on. Null when it can.
    refused: str | None = None


@router.post("/estimate", response_model=EstimateOut)
async def estimate(
    body: EstimateIn, db: SessionDep, rid: RestaurantId
) -> EstimateOut:
    """How many, and how much — before anything is frozen.

    ⚠️ THIS NUMBER MOVES AND THE CONSOLE MUST NOT PRETEND OTHERWISE. It is a
    live count; the number that gets charged is fixed by `POST /campaigns/{}
    /freeze`, and between the two a diner can opt out.
    """
    filters = body.filters()
    recipients = await audience.count(db, rid, filters)
    credit = await campaigns.available_credit(db, rid)

    try:
        quote = pricing.quote(recipients)
    except (pricing.PriceRefused, pricing.NothingToSend) as exc:
        return EstimateOut(
            recipients=recipients,
            label=filters.describe(),
            price_paise_each=int(settings.marketing_price_paise),
            amount_paise=0,
            credit_paise=credit,
            payable_paise=0,
            refused=str(exc),
        )

    applied = min(credit, quote.amount_paise)
    return EstimateOut(
        recipients=quote.recipients,
        label=filters.describe(),
        price_paise_each=quote.price_paise_each,
        amount_paise=quote.amount_paise,
        credit_paise=credit,
        payable_paise=quote.amount_paise - applied,
    )


# ---------------------------------------------------------------- campaigns


class CreateIn(EstimateIn):
    shape_key: str = Field(max_length=32)
    message: str = Field(max_length=MAX_MESSAGE)


class CampaignOut(BaseModel):
    id: int
    status: str
    shape_key: str
    shape_label: str
    message: str
    segment_label: str | None
    recipients_quoted: int
    price_paise_each: int
    amount_paise: int
    credit_applied_paise: int
    credited_paise: int
    sent_count: int
    skipped_count: int
    failed_count: int
    created_at: datetime
    paid_at: datetime | None
    finished_at: datetime | None
    last_error: str | None

    @classmethod
    def of(cls, campaign: Campaign) -> "CampaignOut":
        shape = BY_KEY.get(campaign.shape_key)
        return cls(
            id=campaign.id,
            status=campaign.status.value,
            shape_key=campaign.shape_key,
            shape_label=shape.label if shape else campaign.shape_key,
            message=campaign.message,
            segment_label=campaign.segment_label,
            recipients_quoted=campaign.recipients_quoted,
            price_paise_each=campaign.price_paise_each,
            amount_paise=campaign.amount_paise,
            credit_applied_paise=campaign.credit_applied_paise,
            credited_paise=campaign.credited_paise,
            sent_count=campaign.sent_count,
            skipped_count=campaign.skipped_count,
            failed_count=campaign.failed_count,
            created_at=campaign.created_at,
            paid_at=campaign.paid_at,
            finished_at=campaign.finished_at,
            last_error=campaign.last_error,
        )


async def _owned(db: AsyncSession, rid: int, campaign_id: int) -> Campaign:
    """This restaurant's campaign, or 404.

    ⚠️ SCOPED IN THE QUERY, NOT CHECKED AFTERWARDS. `app/core/tenancy.py` is
    the rule; a `WHERE restaurant_id` that a later edit could forget to apply is
    how one restaurant reads another's campaign.
    """
    campaign = await db.scalar(
        select(Campaign).where(Campaign.id == campaign_id, Campaign.restaurant_id == rid)
    )
    if campaign is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such campaign.")
    return campaign


@router.get("/campaigns", response_model=list[CampaignOut])
async def history(db: SessionDep, rid: RestaurantId, limit: int = 25) -> list[CampaignOut]:
    rows = (
        await db.execute(
            select(Campaign)
            .where(Campaign.restaurant_id == rid)
            .order_by(Campaign.id.desc())
            .limit(max(1, min(limit, 100)))
        )
    ).scalars()
    return [CampaignOut.of(row) for row in rows]


@router.post("/campaigns", response_model=CampaignOut, status_code=201)
async def create(body: CreateIn, db: SessionDep, rid: RestaurantId) -> CampaignOut:
    try:
        campaign = await campaigns.create(
            db,
            rid,
            shape_key=body.shape_key,
            message=body.message,
            filters=body.filters(),
        )
    except campaigns.CampaignError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return CampaignOut.of(campaign)


class PayOut(BaseModel):
    """Everything the browser needs to open checkout, and nothing else."""

    campaign: CampaignOut
    #: Ours, so the console can correlate. Absent when credit covered it all.
    order_id: str | None = None
    #: Cashfree's, short-lived, and the only thing their SDK needs.
    session_id: str | None = None
    #: `sandbox` or `production`, so the SDK is initialised against the same
    #: environment that minted the session — see `api/billing.py:CheckoutOut`.
    mode: str | None = None


@router.post("/campaigns/{campaign_id}/freeze", response_model=PayOut)
async def freeze(campaign_id: int, db: SessionDep, rid: RestaurantId) -> PayOut:
    """Fix the audience and the price, and hand back a signed payment form.

    ⚠️ **A CAMPAIGN FULLY COVERED BY CREDIT IS MARKED PAID HERE, WITHOUT PAYU.**
    PayU will not take a zero-rupee payment, and sending the browser to a
    gateway for ₹0 would strand the campaign in `awaiting_payment` forever. The
    money was already taken — on the campaign that generated the credit — so
    this is a settlement, not a free send.
    """
    campaign = await _owned(db, rid, campaign_id)
    try:
        await campaigns.freeze(db, campaign)
    except campaigns.CampaignError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    except (pricing.PriceRefused, pricing.NothingToSend) as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc

    if campaign.amount_paise <= 0:
        await campaigns.mark_paid(db, campaign, payment_id="credit")
        return PayOut(campaign=CampaignOut.of(campaign))

    restaurant = await db.get(Restaurant, rid)
    try:
        order = await cashfree.create_order(
            order_id=campaign.txnid,
            amount_paise=campaign.amount_paise,
            customer_id=f"restaurant-{rid}",
            customer_phone=(
                getattr(restaurant, "owner_phone", None)
                or getattr(restaurant, "whatsapp_phone", None)
                or "919000000000"
            ),
            customer_email=getattr(restaurant, "support_email", None),
            customer_name=(restaurant.name if restaurant else None),
            return_url=billing_return_url(),
            note=f"NOKVO Dine campaign #{campaign.id}",
        )
    except cashfree.NotConfigured as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Payments are not configured on this deployment.",
        ) from exc
    except cashfree.CashfreeError as exc:
        # ⚠️ 503 AND NOT 500. Minting the session is a NETWORK CALL — PayU's
        # signed form needed none — so a Cashfree outage can fail this step. It
        # is a payment to retry, not a broken page, and §131 records the trade.
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Could not reach the payment gateway. The campaign is saved — try "
            "paying again in a moment.",
        ) from exc

    session = str(order.get("payment_session_id") or "")
    if not session:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The payment gateway returned no session. Nothing has been charged.",
        )

    return PayOut(
        campaign=CampaignOut.of(campaign),
        order_id=campaign.txnid,
        session_id=session,
        mode=settings.cashfree_mode,
    )


@router.post("/campaigns/{campaign_id}/cancel", response_model=CampaignOut)
async def cancel(campaign_id: int, db: SessionDep, rid: RestaurantId) -> CampaignOut:
    campaign = await _owned(db, rid, campaign_id)
    try:
        await campaigns.cancel(db, campaign)
    except campaigns.CampaignError as exc:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from exc
    return CampaignOut.of(campaign)


@router.get("/campaigns/{campaign_id}", response_model=CampaignOut)
async def one(campaign_id: int, db: SessionDep, rid: RestaurantId) -> CampaignOut:
    return CampaignOut.of(await _owned(db, rid, campaign_id))
