"""Subscription billing: the checkout form, and PayU's word about what happened.

⚠️ A VERIFIED RESPONSE IS THE ONLY THING HERE THAT MOVES A STATUS, and two
credentials guard the routes that carry one — a high-entropy path token and the
reverse hash over PayU's own fields. The same bar the wallet webhook sets, for a
stronger reason: this one decides whether a restaurant has paid and may trade.

TWO ENTRY POINTS, ONE DECISION

PayU sends the SAME field shape to the browser redirect (`surl`/`furl`) and to
the server-to-server webhook, so there is one verifier and one state machine
under two thin routes. The only difference is what the caller gets back: a
browser gets a redirect it can follow, a server gets `"ok"`.

⚠️ AND THE REDIRECT IS NOT THE AUTHORITY — IT IS JUST THE FASTEST OF THREE LEGS.
The browser may never come back; a webhook may never have been configured. Both
converge on `service.apply_response`, and `BillingReconciler._settle_pending`
asks PayU directly when neither arrives. All three are idempotent because they
all write through `subscription_charges` and its constraints.

⚠️ `surl` AND `furl` ARE ONE URL, NOT TWO. PayU's `status` field says which
happened, and it is inside the hash. Two URLs would be two code paths for one
fact, and would let a client choose which one to claim.
"""

from __future__ import annotations

import logging
import secrets as _secrets
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, Request, status
from fastapi.responses import PlainTextResponse, RedirectResponse
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import golive, payu, service
from app.core.admin import SuperAdmin
from app.core.config import settings
from app.core.db import as_utc, get_session
from app.models import Restaurant, Subscription
from app.models.plan import BY_CODE

log = logging.getLogger("nokvo.billing")

SessionDep = Annotated[AsyncSession, Depends(get_session)]

router = APIRouter(prefix="/api/admin", tags=["billing"])
hooks = APIRouter(prefix="/api/webhooks/billing", tags=["webhooks"])


class SubscriptionOut(BaseModel):
    plan_code: str
    plan_label: str
    status: str
    term_months: int
    charges_collected: int
    monthly_paise: int
    last_charge_at: str | None = None
    last_charge_paise: int | None = None
    next_debit_on: str | None = None
    term_ends_at: str | None = None
    mandate_instrument: str | None = None
    #: Whether the kitchen may open, and if not, what is still missing. The
    #: console shows the reason rather than a bare "not open yet", because the
    #: two outstanding facts have entirely different remedies.
    blocking: str | None = None


class CheckoutOut(BaseModel):
    """Everything the browser needs to POST, and nothing else.

    ⚠️ `fields` MUST BE POSTED VERBATIM — every key, no extras, no reordering
    of values. The hash covers those values, so a page that adds a helpful
    field or rewrites one invalidates it, and PayU's refusal will not say which.
    """

    action: str
    fields: dict[str, str]


async def _subscription(db: AsyncSession, restaurant_id: int) -> Subscription:
    row = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == restaurant_id)
    )
    if row is None:
        raise HTTPException(
            status.HTTP_404_NOT_FOUND, "This restaurant has no subscription."
        )
    return row


async def _out(db: AsyncSession, row: Subscription) -> SubscriptionOut:
    plan = BY_CODE.get(row.plan_code)
    charged = as_utc(row.last_charge_at)
    ends = as_utc(row.term_ends_at)
    accepted = await golive.terms_accepted(db, row.restaurant_id)
    return SubscriptionOut(
        plan_code=row.plan_code,
        plan_label=plan.label if plan else row.plan_code,
        status=row.status.value,
        term_months=row.term_months,
        charges_collected=row.charges_collected,
        monthly_paise=plan.monthly_paise if plan else 0,
        last_charge_at=charged.isoformat() if charged else None,
        last_charge_paise=row.last_charge_paise,
        next_debit_on=row.next_debit_on.isoformat() if row.next_debit_on else None,
        term_ends_at=ends.isoformat() if ends else None,
        mandate_instrument=(
            row.mandate_instrument.value if row.mandate_instrument else None
        ),
        blocking=golive.why_not(terms_accepted=accepted, subscription=row),
    )


@router.get(
    "/restaurants/{restaurant_id}/subscription", response_model=SubscriptionOut
)
async def show(
    restaurant_id: int, db: SessionDep, actor: SuperAdmin
) -> SubscriptionOut:
    return await _out(db, await _subscription(db, restaurant_id))


@router.post(
    "/restaurants/{restaurant_id}/subscription/checkout",
    response_model=CheckoutOut,
)
async def checkout(
    restaurant_id: int, db: SessionDep, actor: SuperAdmin
) -> CheckoutOut:
    """The signed form that registers the mandate and collects the first month.

    ⚠️ IDEMPOTENT, AND THAT IS THE POINT OF IT BEING A ROUTE RATHER THAN A
    CALCULATION. The pay step can be rendered many times — a refresh, a back
    button, a rep who clicked away and returned — and a fresh `txnid` each time
    would leave a trail of in-flight registration attempts, any of which could
    complete later with none of the others knowing. `service.consent_form`
    mints once and re-signs the same id thereafter.

    ⚠️ NO NETWORK CALL. A PayU outage delays a payment; it cannot fail this.
    """
    row = await _subscription(db, restaurant_id)
    restaurant = await db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such restaurant.")

    return_url = _return_url()
    try:
        fields = await service.consent_form(
            db, row, restaurant, surl=return_url, furl=return_url
        )
    except payu.NotConfigured as exc:
        # Addressed to whoever has to fix it, which is an operator, not a rep.
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"Subscription billing is not configured on this deployment: {exc}",
        ) from None
    except payu.PayUError as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None

    return CheckoutOut(action=payu.checkout_url(), fields=fields)


def _return_url() -> str:
    """Where PayU sends the browser back. Absolute, because PayU requires it.

    ⚠️ AND IT IS INSIDE THE HASH, so a deployment whose `public_base_url` is
    wrong does not fail here — it fails at PayU, after the owner has entered
    their card. That is the §2 trap's exact shape, which is why this refuses up
    front rather than signing a form pointing at `"/api/..."`.
    """
    base = (settings.public_base_url or "").strip().rstrip("/")
    if not base:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "PUBLIC_BASE_URL is unset, so there is no address for PayU to "
            "return the owner to. Set it before taking a payment.",
        )
    if not settings.payu_callback_token:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "PAYU_CALLBACK_TOKEN is unset, so the return endpoint would refuse "
            "the response to a payment already taken.",
        )
    return f"{base}/api/webhooks/billing/payu/return/{settings.payu_callback_token}"


# ----------------------------------------------------------------- the hooks


def _guard(path_token: str) -> None:
    """The path-token half of the two credentials. Raises, or returns."""
    if not settings.payu_callback_token:
        log.error("payu_callback_token is unset; refusing the PayU webhook")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "webhook is not configured"
        )
    if not _secrets.compare_digest(path_token, settings.payu_callback_token):
        log.warning("rejected a PayU callback: bad path token")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "bad token")


async def _handle(request: Request, db: AsyncSession) -> Subscription | None:
    """Verify one PayU form and apply it. The whole decision, once."""
    form = await request.form()
    fields = {k: str(v) for k, v in form.items()}

    # ⚠️ THE HASH COVERS A FIELD SUBSET, NOT THE RAW BODY — the one structural
    # difference from `app/wallet/razorpay.py:verify`, which HMACs the bytes.
    # So the form is parsed first and the CHAIN is what is verified. Reordering
    # or re-encoding the body cannot change the outcome, because the body is
    # not what was signed.
    if not payu.verify_response(fields):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "bad signature")

    return await service.apply_response(db, fields)


@hooks.post("/payu/{path_token}")
async def payu_webhook(
    path_token: str,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> PlainTextResponse:
    """PayU telling us, server to server, what happened to a transaction.

    ⚠️ ALWAYS 200, EVEN FOR A TRANSACTION WE IGNORE. PayU retries anything it is
    told failed, so answering an error for a txnid belonging to the other
    environment sharing this endpoint produces a permanent retry loop over
    somebody else's data. Refusing is for a BAD CREDENTIAL, which is a
    different thing entirely.
    """
    _guard(path_token)
    await _handle(request, db)
    return PlainTextResponse("ok")


@hooks.post("/payu/return/{path_token}")
async def payu_return(
    path_token: str,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    """Where PayU posts the browser back after checkout.

    ⚠️ A POST, NOT A GET, WHICH IS WHY THIS IS A BACKEND ROUTE AND NOT A NEXT
    PAGE. Verification needs the salt, and the salt must never reach the web
    container. So the API verifies and then hands the browser a redirect into
    the console.

    ⚠️ 303, NOT 302. A 302 after a POST may be re-POSTed by some clients, which
    would redeliver a payment response to a handler that is idempotent but
    should not have to rely on it here.
    """
    _guard(path_token)
    row = await _handle(request, db)

    base = (settings.public_base_url or "").rstrip("/")
    if row is None:
        # Verified, but nothing here knows the transaction. Somewhere neutral.
        return RedirectResponse(f"{base}/admin/restaurants", status_code=303)

    paid = row.charges_collected >= 1
    return RedirectResponse(
        f"{base}/admin/restaurants/{row.restaurant_id}/connect"
        f"?{'paid=1' if paid else 'pending=1'}",
        status_code=303,
    )
