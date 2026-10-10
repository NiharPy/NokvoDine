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
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

import json as _json

from app.billing import trial
from app.billing import cancellation, cashfree, golive, payu, service
from app.billing.service import price_is_agreed
from app.core.admin import SuperAdmin
from app.core.config import settings
from app.core.db import as_utc, get_session
from app.marketing.campaigns import is_campaign_txnid
from app.models import Restaurant, Subscription
from app.models.plan import (
    BY_CODE,
    MIN_MONTHLY_PAISE,
    MONTHLY_PAISE,
    PLANS,
    monthly_within_bounds,
)

log = logging.getLogger("nokvo.billing")

SessionDep = Annotated[AsyncSession, Depends(get_session)]

router = APIRouter(prefix="/api/admin", tags=["billing"])
hooks = APIRouter(prefix="/api/webhooks/billing", tags=["webhooks"])


class SubscriptionOut(BaseModel):
    #: ⚠️ ON THE PAYLOAD RATHER THAN LOOKED UP BY THE CALLER. The owner's cancel
    #: dialog asks them to TYPE this to confirm, so the name it checks against
    #: has to be the server's, not one assembled from whatever other endpoint a
    #: page happened to have loaded. A confirmation compared against the wrong
    #: string is a guard that either never passes or never guards.
    restaurant_name: str = ""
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

    #: ⚠️ WHOLE DAYS, ROUNDED UP, AND NULL THE MOMENT THE WINDOW CLOSES. A rep
    #: chasing a conversion needs "three days left", not a timestamp to subtract
    #: in their head — and with no mandate taken up front, chasing is the only
    #: thing that converts a trial.
    trial_days_left: int | None = None
    trial_ends_at: str | None = None

    # ------------------------------------------------- leaving (README §182)
    #
    # ⚠️ ON THE SHARED SHAPE, NOT AN OWNER-ONLY ONE. A rep looking at a
    # restaurant needs to know it is on its way out at least as much as the
    # owner does — "why is this kitchen shutting on Tuesday" is a support call
    # either way, and two shapes would mean the staff console answered it only
    # after somebody remembered to add the field twice.
    #: When they pressed it, and settled. NULL means no cancellation pending.
    cancel_requested_at: str | None = None
    #: The date service stops — always the current term's end.
    cancel_effective_on: str | None = None
    #: When the term actually ended. The purge clock starts here.
    ended_at: str | None = None
    #: What settling the rest of the term would cost TODAY, in paise. Quoted
    #: live rather than stored, because it shrinks as the term runs down.
    cancel_balance_paise: int = 0


class CheckoutIn(BaseModel):
    """The plan and price a rep agreed, for a trial that is converting (§215).

    ⚠️ **OPTIONAL, BECAUSE THE ORDINARY PATH ALREADY CHOSE BOTH.** A restaurant
    onboarded with a plan has them on its row before this route is ever called,
    and the pay step POSTs here with no body at all. Making this required would
    break that caller to serve the trial case.

    ⚠️ AND THE RANGE IS ENFORCED HERE, NOT ONLY IN THE BROWSER — the same
    argument `RestaurantCreateIn.monthly_paise` makes: this number is registered
    on a mandate the bank honours for the whole term, so a typo that reached it
    would debit the wrong sum every month until somebody re-registered.
    """

    plan_code: str | None = Field(default=None, min_length=1, max_length=32)
    monthly_paise: int | None = Field(default=None)

    @field_validator("monthly_paise")
    @classmethod
    def _within_bounds(cls, value: int | None) -> int | None:
        if value is None:
            return None
        if not monthly_within_bounds(value):
            raise ValueError(
                f"the monthly price must be between "
                f"{MIN_MONTHLY_PAISE // 100} and {MONTHLY_PAISE // 100} rupees"
            )
        return value


class CheckoutOut(BaseModel):
    """Signed PayU form fields; the browser must POST them verbatim."""

    action: str | None = None
    fields: dict[str, str] | None = None
    subscription_id: str | None = None
    session_id: str | None = None
    mode: str | None = None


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
    restaurant = await db.get(Restaurant, row.restaurant_id)
    return SubscriptionOut(
        restaurant_name=restaurant.name if restaurant else "",
        plan_code=row.plan_code,
        plan_label=plan.label if plan else row.plan_code,
        status=row.status.value,
        term_months=row.term_months,
        charges_collected=row.charges_collected,
        # ⚠️ **THE ROW, NOT THE PLAN, AND THIS WAS WRONG UNTIL README §182.**
        # `plan.monthly_paise` is the ₹7,500 CEILING in `app/models/plan.py`;
        # the figure actually registered on the mandate and actually debited is
        # `subscriptions.monthly_paise`, the price a rep agreed. A restaurant
        # negotiated to ₹2,500 was shown ₹7,500 a month on the staff console
        # while Cashfree took ₹2,500. The commit that moved three other readers
        # onto the row missed this one, and nothing displayed it to an owner
        # until now — a cancellation balance computed from the wrong figure
        # would have been an overcharge.
        monthly_paise=row.monthly_paise,
        last_charge_at=charged.isoformat() if charged else None,
        last_charge_paise=row.last_charge_paise,
        next_debit_on=row.next_debit_on.isoformat() if row.next_debit_on else None,
        term_ends_at=ends.isoformat() if ends else None,
        mandate_instrument=(
            row.mandate_instrument.value if row.mandate_instrument else None
        ),
        blocking=golive.why_not(terms_accepted=accepted, subscription=row),
        trial_days_left=trial.days_left(row),
        trial_ends_at=(
            row.trial_ends_at.isoformat() if row.trial_ends_at else None
        ),
        cancel_requested_at=(
            requested.isoformat() if (requested := as_utc(row.cancel_requested_at))
            else None
        ),
        cancel_effective_on=(
            effective.isoformat()
            if (effective := as_utc(row.cancel_effective_on)) else None
        ),
        ended_at=(
            ended_on.isoformat() if (ended_on := as_utc(row.ended_at)) else None
        ),
        # ⚠️ QUOTED LIVE, NEVER STORED. The balance shrinks every month the term
        # runs down, so a figure written at any earlier moment is one the owner
        # would be overcharged by. Zero once nothing is left to settle, and zero
        # for a cancellation already recorded — there is nothing more to pay.
        cancel_balance_paise=(
            0 if cancellation.pending(row) else cancellation.balance_paise(row)
        ),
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
    # ⚠️ **WITHOUT THIS, A CASHFREE CHECKOUT CARRIES `"action": null` AND THE
    # CONSOLE POSTS IT TO PayU.** One model covers two gateways, so every field
    # of the other one serializes as null rather than being absent — and the
    # browser discriminated on key presence, for which null is present. Every
    # Cashfree mandate died in `Object.entries(null)` with "could not open the
    # payment page". `lib/api.ts` now reads values too; this makes the body
    # honest about which gateway answered.
    response_model_exclude_none=True,
)
async def checkout(
    restaurant_id: int,
    db: SessionDep,
    actor: SuperAdmin,
    body: CheckoutIn | None = None,
) -> CheckoutOut:
    """The PayU form that registers the mandate and collects month one.

    ⚠️ IDEMPOTENT, AND THAT IS THE POINT OF IT BEING A ROUTE RATHER THAN A
    CALCULATION. The pay step can be rendered many times — a refresh, a back
    button, a rep who clicked away and returned — and a fresh subscription id
    each time would leave a trail of in-flight registrations, any of which could
    complete later with none of the others knowing. `service.consent_form`
    mints once and reuses the same id thereafter.

    ⚠️ **THIS MAKES A NETWORK CALL, WHICH THE PayU VERSION DID NOT.** A Cashfree
    outage can therefore fail the step rather than merely delay a payment. It is
    reported as 503 — a thing to retry — rather than as a broken page, which is
    the most that can be done about it. §131 records the trade.
    """
    row = await _subscription(db, restaurant_id)
    restaurant = await db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such restaurant.")

    # ⚠️ **THE CONVERSION PATH FOR A TRIAL (§215), AND THE ONLY PLACE EITHER
    # NUMBER IS CHOSEN FOR ONE.** A trial is sold with no plan and no price, so
    # its row carries the trial plan and a `monthly_paise` of 0 — see
    # `api/admin.py` and `billing/service.price_is_agreed`. Supplying them here
    # is what turns that row into a sale.
    #
    # ⚠️ AND IT WRITES THEM ONLY WHILE THAT IS STILL TRUE. Once a price is
    # agreed, re-POSTing this route must not be able to move it: the amount is
    # frozen onto a mandate the bank honours for the whole term, and the pay
    # step renders this route repeatedly — a refresh, a back button, a rep who
    # clicked away. So an agreed row ignores a body rather than taking it, and
    # says so instead of silently re-pricing.
    if body is not None and (body.plan_code or body.monthly_paise is not None):
        if price_is_agreed(row):
            raise HTTPException(
                status.HTTP_409_CONFLICT,
                f"This restaurant is already on {row.plan_code} at "
                f"{row.monthly_paise // 100} rupees a month. Changing a plan "
                f"after it is agreed means registering a new mandate, which "
                f"this route does not do.",
            )
        plan = BY_CODE.get(body.plan_code or "")
        if plan is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                f"{body.plan_code!r} is not a plan. Choose one of: "
                f"{', '.join(p.code for p in PLANS)}.",
            )
        if body.monthly_paise is None:
            raise HTTPException(
                status.HTTP_422_UNPROCESSABLE_ENTITY,
                "Agree a monthly price as well as a plan — the plan decides "
                "the term, not the amount.",
            )
        row.plan_code = plan.code
        row.term_months = plan.months
        row.monthly_paise = body.monthly_paise
        await db.commit()

    # ⚠️ REFUSED HERE RATHER THAN LEFT TO THE GATEWAY BRANCHES, so a rep reading
    # the console is told what to do instead of being handed a 409 that names a
    # payment provider. `consent_form` refuses it too — that is the boundary,
    # this is where somebody meets it.
    if not price_is_agreed(row):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "This restaurant is on a free trial with no plan agreed yet. "
            "Choose a plan and a monthly price to convert it.",
        )

    return_url = _cashfree_return_url() if row.gateway == "cashfree" else _return_url()
    try:
        session = await service.consent_form(
            db, row, restaurant, surl=return_url, furl=return_url
        )
    except (payu.NotConfigured, cashfree.NotConfigured) as exc:
        # Addressed to whoever has to fix it, which is an operator, not a rep.
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            f"Subscription billing is not configured on this deployment: {exc}",
        ) from None
    except (payu.PayUError, cashfree.CashfreeError) as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None

    if row.gateway == "cashfree":
        return CheckoutOut(**session)
    return CheckoutOut(action=payu.checkout_url(), fields=session)


def _cashfree_return_url() -> str:
    base = (settings.public_base_url or "").strip().rstrip("/")
    if not base or not settings.billing_callback_token:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "PUBLIC_BASE_URL or BILLING_CALLBACK_TOKEN is not configured",
        )
    return f"{base}/api/webhooks/billing/return/{settings.billing_callback_token}"


def _return_url() -> str:
    """Where PayU sends the browser back. Absolute, because they require it.

    ⚠️ A WRONG `public_base_url` DOES NOT FAIL HERE — it fails at Cashfree,
    after the owner has entered their card. That is the §2 trap's exact shape,
    which is why this refuses up front rather than handing over a return address
    pointing at `"/api/..."`.

    ⚠️ AND BOTH GUARDS ARE LOAD-BEARING. §130 records a copy of this function in
    `api/marketing.py` that reimplemented the string and kept neither — so an
    owner could be sent to pay for something whose response could never come
    back. That copy is gone; this is the one definition.
    """
    base = (settings.public_base_url or "").strip().rstrip("/")
    if not base:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "PUBLIC_BASE_URL is unset, so there is no address for PayU "
            "to return the owner to. Set it before taking a payment.",
        )
    if not settings.payu_callback_token:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "PAYU_CALLBACK_TOKEN is unset, so the return endpoint would "
            "refuse the response to a payment already taken.",
        )
    return f"{base}/api/webhooks/billing/payu/return/{settings.payu_callback_token}"


# ----------------------------------------------------------------- the hooks


def _guard(path_token: str) -> None:
    """The path-token half of the two credentials. Raises, or returns."""
    if not settings.billing_callback_token:
        log.error("the billing callback token is unset; refusing the webhook")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "webhook is not configured"
        )
    if not _secrets.compare_digest(path_token, settings.billing_callback_token):
        log.warning("rejected a Cashfree callback: bad path token")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "bad token")


async def _handle(request: Request, db: AsyncSession) -> Subscription | None:
    """Verify one Cashfree webhook and apply it. The whole decision, once.

    ⚠️ **THE RAW BODY IS READ FIRST AND IS WHAT IS VERIFIED. THIS INVERTS THE
    RULE THAT STOOD HERE UNTIL §131.**

    PayU hashed a subset of NAMED FIELDS, so this function used to parse the
    form and verify the chain — and said, correctly at the time, that
    *"reordering or re-encoding the body cannot change the outcome, because the
    body is not what was signed."*

    Cashfree signs `x-webhook-timestamp + THE EXACT BYTES`. So parsing first and
    verifying a re-serialized payload would pass every local test — a dict we
    dumped ourselves round-trips perfectly — and reject every live webhook,
    because Python's separators and key order are not Cashfree's. `await
    request.body()` happens before anything touches the payload, and
    `cashfree.verify_webhook` takes `bytes` so the mistake cannot be written.

    `app/wallet/razorpay.py:verify` HMACs the bytes too — what was once the
    structural difference between the two is now the thing they agree on.
    """
    raw = await request.body()
    if not cashfree.verify_webhook(
        raw,
        request.headers.get("x-webhook-timestamp", ""),
        request.headers.get("x-webhook-signature", ""),
    ):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "bad signature")

    try:
        payload = _json.loads(raw or b"{}")
    except ValueError:
        # Verified as theirs and still unreadable. Not a credential problem, so
        # not a refusal — see the 200 rule on the route below.
        log.warning("billing: a verified Cashfree webhook had an unreadable body")
        return None

    return await service.apply_response(db, _verdict_from(payload))


def _verdict_from(payload: dict) -> dict:
    """Cashfree's webhook, in the shape `service.apply_response` reads.

    ⚠️ THE SAME TRANSLATION `reconciler._as_verdict` DOES FOR THE POLL, and it
    exists at the edge for the same reason: the state machine must see one shape
    however a verdict arrived, or there are two sets of rules and the untested
    one is whichever a reader forgets.

    ⚠️ AND A SUBSCRIPTION WEBHOOK AND AN ORDER WEBHOOK ARE DIFFERENT SHAPES.
    One carries `subscription_id`, the other `order.order_id`; both end up in
    `txnid`, which is what the `nk…` / `mk…` prefix routing reads.
    """
    data = payload.get("data") or {}
    order = data.get("order") or {}
    payment = data.get("payment") or {}
    subscription = data.get("subscription") or {}
    refund = data.get("refund") or {}

    # ⚠️ **A REFUND IS A THIRD SHAPE, AND IT IS NOT A PAYMENT VERDICT.** It
    # carries `data.refund.order_id` — not `data.order.order_id` — and a
    # `refund_status` whose vocabulary overlaps payments' (`SUCCESS`,
    # `PENDING`) while meaning the opposite thing about the order. Routed as a
    # payment, a successful refund would read as a successful PAYMENT and could
    # send a cancelled order to the kitchen. `kind` is what stops that.
    if refund:
        return {
            "kind": "refund",
            "txnid": str(refund.get("order_id") or ""),
            "status": str(refund.get("refund_status") or ""),
            "payment_id": str(refund.get("cf_refund_id") or ""),
            "amount": str(refund.get("refund_amount") or ""),
            "instrument": "",
            "reason": str(refund.get("refund_note") or ""),
        }

    txnid = (
        str(order.get("order_id") or "")
        or str(subscription.get("subscription_id") or "")
        or str(data.get("subscription_id") or "")
    )
    method = payment.get("payment_method")
    if isinstance(method, dict):
        # Cashfree nests the instrument one level down, keyed by its own name.
        instrument = next(iter(method), "")
    else:
        instrument = str(method or "")

    return {
        "kind": "payment",
        "txnid": txnid,
        "status": str(
            payment.get("payment_status")
            or subscription.get("subscription_status")
            or order.get("order_status")
            or ""
        ),
        "payment_id": str(
            payment.get("cf_payment_id") or subscription.get("cf_subscription_id") or ""
        ),
        "amount": str(payment.get("payment_amount") or order.get("order_amount") or ""),
        "instrument": instrument,
        "reason": str(
            (payment.get("error_details") or {}).get("error_description")
            if isinstance(payment.get("error_details"), dict)
            else payment.get("error_details") or ""
        ),
    }


@hooks.post("/{path_token}")
async def billing_webhook(
    path_token: str,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> PlainTextResponse:
    """Cashfree telling us, server to server, what happened to a transaction.

    ⚠️ ALWAYS 200, EVEN FOR A TRANSACTION WE IGNORE. Cashfree retries anything
    it is told failed, so answering an error for an id belonging to the other
    environment sharing this endpoint produces a permanent retry loop over
    somebody else's data. Refusing is for a BAD CREDENTIAL, which is a different
    thing entirely.
    """
    _guard(path_token)
    await _handle(request, db)
    return PlainTextResponse("ok")


def _payu_guard(path_token: str) -> None:
    if not settings.payu_callback_token:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "webhook is not configured")
    if not _secrets.compare_digest(path_token, settings.payu_callback_token):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "bad token")


async def _handle_payu(request: Request, db: AsyncSession) -> Subscription | None:
    form = await request.form()
    fields = {key: str(value) for key, value in form.items()}
    if not payu.verify_response(fields):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "bad signature")
    return await service.apply_response(db, fields)


@hooks.post("/payu/{path_token}")
async def payu_webhook(
    path_token: str, request: Request, db: AsyncSession = Depends(get_session)
) -> PlainTextResponse:
    """PayU server-to-server callback for subscription and legacy campaign events."""
    _payu_guard(path_token)
    await _handle_payu(request, db)
    return PlainTextResponse("ok")


@hooks.post("/payu/return/{path_token}")
async def payu_return(
    path_token: str, request: Request, db: AsyncSession = Depends(get_session)
) -> RedirectResponse:
    """Verify PayU's browser POST before redirecting to the console."""
    _payu_guard(path_token)
    row = await _handle_payu(request, db)
    base = (settings.public_base_url or "").rstrip("/")
    if row is None:
        return RedirectResponse(f"{base}/admin/restaurants", status_code=303)
    return RedirectResponse(
        f"{base}/admin/restaurants/{row.restaurant_id}/connect?"
        f"{'paid=1' if row.charges_collected else 'pending=1'}",
        status_code=303,
    )


async def _returning_id(request: Request) -> str:
    """The transaction id this return carries, from wherever it was put.

    Cashfree may hand the id back on the query string or in a form body
    depending on the surface, so both are read.
    """
    identifier = (request.query_params.get("subscription_id")
                  or request.query_params.get("order_id") or "").strip()
    if not identifier:
        try:
            form = await request.form()
            identifier = str(
                form.get("subscription_id") or form.get("order_id") or ""
            ).strip()
        except Exception:  # noqa: BLE001 — a bodyless GET is the normal case
            identifier = ""
    return identifier


async def _returning_subscription(
    identifier: str, db: AsyncSession
) -> Subscription | None:
    """The subscription one of our ids belongs to, read-only.

    ⚠️ TAKES THE ID, NOT THE REQUEST, so the caller reads the body once and
    both the prefix test and the lookup see the same string.

    An id we do not recognise is None rather than an error — it is routinely the
    other environment sharing this endpoint, exactly as the webhook's 200 rule
    describes.
    """
    if not identifier:
        return None
    return await db.scalar(
        select(Subscription).where(Subscription.mandate_txnid == identifier)
    )


# ⚠️ A GET, BECAUSE THAT IS WHAT CASHFREE DOES. The PayU version was a POST —
# their return carried a signed field set — and keeping both methods "in case"
# was speculative: it bought nothing, and two methods on one handler generate
# two OpenAPI operations with the same name, which FastAPI warns about. A
# gateway that starts posting can have a route on the day it does.
@hooks.get("/return/{path_token}")
async def billing_return(
    path_token: str,
    request: Request,
    db: AsyncSession = Depends(get_session),
) -> RedirectResponse:
    """Where the browser lands after checkout.

    ⚠️ KEPT AS A POST ROUTE EVEN THOUGH CASHFREE REDIRECTS WITH A GET. The
    verification secret must never reach the web container, so a return that
    carries anything to verify belongs on the API — and leaving the shape alone
    means a gateway that starts POSTing again needs no new route.

    ⚠️ AND IT READS STATE, IT DOES NOT WRITE IT. §124 drew this line and §129
    restated it: a return URL is a redirect the payer's browser follows, and a
    browser is not evidence. The webhook above is what marks anything paid.

    ⚠️ 303, NOT 302. A 302 after a POST may be re-POSTed by some clients, which
    would redeliver a payment response to a handler that is idempotent but
    should not have to rely on it here.
    """
    _guard(path_token)

    # ⚠️ **TWO PRODUCTS RETURN THROUGH THIS ONE ROUTE, AND THE PREFIX IS HOW
    # THEY ARE TOLD APART** — the rule `billing/service.py` already applies to
    # an inbound verdict, read here for an outbound redirect. `mk…` is a
    # campaign, and a campaign has no subscription to look up, so without this
    # an owner who had just paid for one was sent to the restaurant LIST: not a
    # failure, since the webhook is what marks anything paid, but no answer
    # either to the question they had just spent money on.
    identifier = await _returning_id(request)
    base = (settings.public_base_url or "").rstrip("/")
    if is_campaign_txnid(identifier):
        # ⚠️ NO `paid=1` HINT. The marketing page reads its campaigns from the
        # server, which is the same rule the connect page states about its own
        # query string: a redirect is unverifiable, so it may carry a
        # destination and never a verdict.
        return RedirectResponse(f"{base}/marketing", status_code=303)

    # ⚠️ **NO SIGNATURE CHECK HERE, AND NO WRITE EITHER.** The old PayU return
    # was a signed POST, so it could safely share `_handle` with the webhook.
    # Cashfree returns the browser with a plain redirect carrying nothing to
    # verify — so running the webhook's verifier on it would 403 every owner who
    # ever completed a payment. What makes that safe is that this route only
    # READS: the webhook is the sole thing that marks anything paid, which is the
    # line §124 drew and §129 restated.
    row = await _returning_subscription(identifier, db)

    if row is None:
        # Nothing here knows the transaction. Somewhere neutral.
        return RedirectResponse(f"{base}/admin/restaurants", status_code=303)

    paid = row.charges_collected >= 1
    return RedirectResponse(
        f"{base}/admin/restaurants/{row.restaurant_id}/connect"
        f"?{'paid=1' if paid else 'pending=1'}",
        status_code=303,
    )
