"""The owner's own plan: what they are on, and how to end it. README §182.

⚠️ **THIS IS THE FIRST BILLING SURFACE AN OWNER HAS EVER HAD.** Everything
about a restaurant's subscription lived under `/api/admin` behind `SuperAdmin`:
they could not read their plan, let alone end it. Leaving meant emailing
support and waiting for a person, which
`app/legal/restaurant-deletion/v1.md` §2 documents as the only route.

⚠️ **TENANT-SCOPED, AND IT TAKES NO `restaurant_id`.** `app/core/admin.py` says
why, and `tests/api/test_route_authz.py` walks the assembled app and fails the
build "if any route OUTSIDE `/api/admin` accepts a `restaurant_id` parameter".
The session is the tenant. A cross-tenant billing leak would be somebody else's
plan, price and termination date.

⚠️ **THE SHAPE IS `billing.SubscriptionOut`, DELIBERATELY REUSED.** The staff
console and the owner console show the same facts about the same row, and two
schemas would drift the moment one of them gained a field — which is exactly
how `monthly_paise` came to display a ₹7,500 catalogue price beside a ₹2,500
debit for as long as it did.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import CurrentUser
from app.api.billing import _cashfree_return_url as billing_return_url
from app.api.billing import SubscriptionOut, _out
from app.billing import cancellation, cashfree
from app.core.audit import record
from app.core.config import settings
from app.core.db import get_session
from app.core.tenancy import RestaurantId
from app.models import Restaurant, Subscription

log = logging.getLogger("nokvo.api.subscription")

SessionDep = Annotated[AsyncSession, Depends(get_session)]

router = APIRouter(prefix="/api/subscription", tags=["subscription"])


class CancelIn(BaseModel):
    #: Why they are leaving, if they want to say. Optional, and never a gate:
    #: a required reason on the way out is a retention tactic, not a form field.
    reason: str | None = Field(default=None, max_length=200)


class CancelOut(BaseModel):
    """What the browser needs to finish, or nothing if it already has.

    ⚠️ `done` IS TRUE ONLY WHEN THERE WAS NOTHING TO PAY. Every other case hands
    back a Cashfree session and waits for the webhook — the cancellation is not
    recorded until the money is, because Terms §12.2 makes the remainder of the
    term payable on leaving and a cancellation taken on trust is a restaurant
    that left without settling.
    """

    done: bool = False
    balance_paise: int = 0
    order_id: str | None = None
    session_id: str | None = None
    mode: str | None = None
    subscription: SubscriptionOut


async def _mine(db: AsyncSession, restaurant_id: int) -> Subscription:
    row = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == restaurant_id)
    )
    if row is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "You do not have a plan yet."
        )
    return row


@router.get("", response_model=SubscriptionOut)
async def show(restaurant_id: RestaurantId, db: SessionDep) -> SubscriptionOut:
    return await _out(db, await _mine(db, restaurant_id))


@router.post("/cancel", response_model=CancelOut)
async def cancel(
    body: CancelIn,
    restaurant_id: RestaurantId,
    db: SessionDep,
    actor: CurrentUser,
) -> CancelOut:
    """End the plan at the end of the current term, once the balance is settled.

    ⚠️ **NOTHING IS ENDED HERE.** This quotes the balance and mints a payment.
    `app/billing/cancellation.py:apply_payment` records the cancellation when
    Cashfree says the money landed, and the sweeper shuts the kitchen when the
    term runs out. An owner who opens the dialog and closes the tab has
    cancelled nothing.

    ⚠️ **THE AUDIT ROW IS WRITTEN FOR THE ATTEMPT, NOT THE OUTCOME**, and that
    is on purpose: "who pressed Cancel plan, and when" is the question support
    is asked, and it has to have an answer even for the attempts that were
    never paid for.
    """
    row = await _mine(db, restaurant_id)
    try:
        txnid, balance = await cancellation.start(db, row)
    except cancellation.CancellationError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from exc

    record(
        db,
        actor=actor,
        action="subscription.cancel_requested",
        target_type="restaurant",
        target_id=restaurant_id,
        detail={"balance_paise": balance, "txnid": txnid,
                "reason": body.reason or ""},
    )

    # ⚠️ NOTHING LEFT TO PAY MEANS NOTHING TO SEND THEM TO. Cashfree will not
    # take a zero-rupee order, and a browser bounced to a gateway for ₹0 would
    # strand the cancellation forever — the same trap `marketing.freeze`
    # records for a campaign fully covered by credit.
    if balance <= 0:
        await cancellation.complete(db, row, reason=body.reason)
        await db.commit()
        await db.refresh(row)
        return CancelOut(done=True, subscription=await _out(db, row))

    restaurant = await db.get(Restaurant, restaurant_id)
    try:
        order = await cashfree.create_order(
            order_id=txnid,
            amount_paise=balance,
            customer_id=f"restaurant-{restaurant_id}",
            customer_phone=(
                getattr(restaurant, "owner_phone", None) or "919000000000"
            ),
            customer_email=getattr(restaurant, "support_email", None),
            customer_name=(restaurant.name if restaurant else None),
            return_url=billing_return_url(),
            note="NOKVO Dine — settling the rest of the term",
        )
    except cashfree.NotConfigured as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Payments are not configured on this deployment.",
        ) from exc
    except cashfree.CashfreeError as exc:
        # 503 and not 500, for `marketing.freeze`'s reason: minting the session
        # is a network call, so a gateway outage fails this step. It is a
        # payment to retry, not a broken page — and nothing has been cancelled.
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Could not reach the payment gateway. Nothing has changed — try "
            "again in a moment.",
        ) from exc

    session = str(order.get("payment_session_id") or "")
    if not session:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "The payment gateway returned no session. Nothing has changed.",
        )

    # The txnid is committed now so the webhook can find this row, even though
    # the cancellation itself is not recorded until that webhook arrives.
    await db.commit()
    await db.refresh(row)
    return CancelOut(
        balance_paise=balance,
        order_id=txnid,
        session_id=session,
        mode=settings.cashfree_mode,
        subscription=await _out(db, row),
    )


@router.post("/reactivate", response_model=SubscriptionOut)
async def reactivate(
    restaurant_id: RestaurantId, db: SessionDep, actor: CurrentUser
) -> SubscriptionOut:
    """Change their mind, any time before the data is purged.

    ⚠️ **IT DOES NOT BRING THE MANDATE BACK**, and the console must not imply
    it does. Cashfree has no un-cancel: collecting again needs a new mandate
    through the ordinary checkout. What this restores is the data, and — if the
    term is still running — the service they already paid for.
    """
    row = await _mine(db, restaurant_id)
    if not cancellation.pending(row):
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This plan is not set to end."
        )

    await cancellation.reactivate(db, row)
    record(
        db,
        actor=actor,
        action="subscription.reactivated",
        target_type="restaurant",
        target_id=restaurant_id,
        detail={},
    )
    await db.commit()
    await db.refresh(row)
    return await _out(db, row)
