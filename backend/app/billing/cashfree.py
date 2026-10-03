"""Cashfree: one authenticated client, and proving a webhook is theirs.

⚠️ **THIS IS THE WHOLE SECURITY SURFACE OF SUBSCRIPTION BILLING, AND IT IS ONE
MODULE ON PURPOSE** — the same claim `payu.py` made, for the same reason. What
changed underneath it is everything about *how* a message is proven.

**THE SIGNING RULE IS THE INVERSE OF PayU'S, AND THAT IS THE ONE THING TO READ
TWICE.** PayU hashed a pipe-delimited list of named fields with a shared salt,
which is why `api/billing.py` could say *"the form is parsed first and the CHAIN
is what is verified… reordering or re-encoding the body cannot change the
outcome, because the body is not what was signed."*

Cashfree signs **the raw bytes**:

    base64(HMAC-SHA256(x-webhook-timestamp + raw_body, secret))

So the body IS what was signed. A route that parses first and verifies against
a re-serialized payload passes every local test — `json.dumps` of a dict we
just built round-trips fine — and rejects every live webhook, because Python's
separators, key order and unicode escaping are not Cashfree's. `verify_webhook`
therefore takes `bytes`, never a `dict`, and there is no overload that takes
one.

THREE THINGS HAPPEN HERE AND THEY ARE NOT SYMMETRICAL.

    create_order / create_subscription   outbound, and the browser finishes it
    charge / get_order / get_payments    outbound, retryable
    verify_webhook                       a decision about money somebody else
                                         says arrived

⚠️ **AN UNSET SECRET REFUSES EVERYTHING.** What the webhook secret attests to is
whether a restaurant has paid and may therefore trade, so unset is not
"checking is off" — it is "this deployment marks any restaurant paid for anyone
who finds the URL". `payu.py` made this argument and it survives the gateway
that prompted it.

MONEY ON THE WIRE

⚠️ **CASHFREE TAKES A JSON NUMBER IN RUPEES, WHERE PayU TOOK A DECIMAL STRING.**
README §5 is absolute that amounts are integer paise everywhere in our state and
on our own wire, so exactly one place converts — `rupees` — and it does it with
integer arithmetic. The failure mode is milder than PayU's (no hash covers it)
and the rule is unchanged: convert once, at the edge, never twice.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import re
from typing import Any

import httpx

from app.core.config import settings

log = logging.getLogger("nokvo.billing.cashfree")

#: Where the API lives.
#:
#: ⚠️ CHOSEN BY `cashfree_mode`, NEVER SNIFFED FROM THE CREDENTIAL. A key-prefix
#: heuristic is how a live credential ends up talking to sandbox and looking
#: like it worked; `app/core/deployment.py` refuses to boot on a mismatch rather
#: than letting this module guess. Inherited verbatim from the PayU block it
#: replaces, because the trap is the gateway's shape, not the gateway.
BASE = {
    "sandbox": "https://sandbox.cashfree.com/pg",
    "production": "https://api.cashfree.com/pg",
}

#: The dated API contract. Cashfree versions by date and an omitted header is a
#: refusal, not a default.
API_VERSION = "2026-01-01"

#: Subscription statuses that mean the mandate is usable.
ACTIVE_SUBSCRIPTION = frozenset({"ACTIVE"})

#: What `payment_status` reads on money that actually moved.
SUCCESS = "SUCCESS"


class CashfreeError(RuntimeError):
    """Cashfree refused, or is not configured."""

    #: HTTP status Cashfree answered with, or None when it was never reached.
    #:
    #: ⚠️ **"REFUSED" AND "UNREACHABLE" NEED DIFFERENT ANSWERS AND USED TO GET
    #: THE SAME ONE.** A 4xx means the data is wrong and will still be wrong in
    #: a minute; no status at all means the call never landed and retrying is
    #: exactly right. Telling an operator to "try again in a moment" when
    #: Cashfree has rejected a restaurant's NAME sends them round a loop that
    #: cannot terminate — which is what happened on 2026-09-15.
    status_code: int | None = None

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


class NotConfigured(CashfreeError):
    """No credentials on this deployment. Never reaches a restaurant."""


def configured() -> bool:
    return bool(settings.cashfree_app_id and settings.cashfree_secret_key)


def base_url() -> str:
    return BASE[settings.cashfree_mode]


def rupees(paise: int) -> float:
    """Integer paise to the rupee amount Cashfree wants.

    ⚠️ INTEGER ARITHMETIC, THEN ONE DIVISION. `paise / 100` on a large value is
    a float all the way down and can land a fraction of a paisa off; splitting
    the whole and the remainder first keeps the rupee part exact. The result is
    rounded to two places because that is the resolution money has, and because
    a value like `1500.0000000000002` is a refusal whose message names no field.
    """
    whole, part = divmod(int(paise), 100)
    return round(whole + part / 100, 2)


def _headers() -> dict[str, str]:
    if not configured():
        raise NotConfigured("CASHFREE_APP_ID / CASHFREE_SECRET_KEY are unset")
    return {
        "x-client-id": settings.cashfree_app_id,
        "x-client-secret": settings.cashfree_secret_key,
        "x-api-version": API_VERSION,
        "Content-Type": "application/json",
    }


async def _call(
    method: str, path: str, *, json: dict | None = None,
    idempotency_key: str | None = None,
) -> dict:
    """One authenticated call. Never raises anything but `CashfreeError`.

    ⚠️ THE REFUSAL BODY IS KEPT VERBATIM, for `subscription_charges.last_error`'s
    reason: Cashfree's message is addressed to whoever has to fix it, and a
    paraphrase loses the specificity. The same rule §127 applied to Meta's
    template rejections and the 2026-08-27 currency incident settled first.
    """
    url = f"{base_url()}{path}"
    headers = _headers()
    if idempotency_key:
        headers["x-idempotency-key"] = idempotency_key
    try:
        async with httpx.AsyncClient(timeout=20.0) as http:
            response = await http.request(method, url, headers=headers, json=json)
    except httpx.HTTPError as exc:
        raise CashfreeError(f"could not reach Cashfree: {exc}") from exc

    try:
        body = response.json()
    except ValueError:
        detail = response.text[:300]
        log.error("Cashfree answered %s %s with non-JSON: %s", method, path, detail)
        raise CashfreeError(detail or "Cashfree returned an empty body") from None

    if response.status_code >= 400:
        detail = str(body.get("message") or body)[:300]
        log.error(
            "Cashfree refused %s %s (%s): %s", method, path, response.status_code, detail
        )
        raise CashfreeError(detail, status_code=response.status_code)

    return body if isinstance(body, dict) else {"data": body}


# ----------------------------------------------------------------- one-offs


async def create_order(
    *,
    order_id: str,
    amount_paise: int,
    customer_id: str,
    customer_phone: str,
    customer_email: str | None = None,
    customer_name: str | None = None,
    return_url: str | None = None,
    note: str = "",
    expires_at: str | None = None,
) -> dict:
    """An ordinary single payment. Returns the order, with a session id.

    ⚠️ **THE RESPONSE IS NOT A URL.** PayU handed us a signed form and the
    browser posted it, so a PayU outage was a payment the owner retried. Here
    the session id is minted by a NETWORK CALL first — which means a Cashfree
    outage can fail the step that creates it. Callers must present that as a
    retryable payment rather than as a broken page; `api/marketing.py` raises
    503 with that wording.

    `order_id` is ours and is what the webhook echoes back — the `mk…` / `nk…`
    prefix routing in `billing/service.py` reads it exactly as it read `txnid`.
    """
    payload: dict[str, Any] = {
        "order_id": order_id,
        "order_amount": rupees(amount_paise),
        "order_currency": "INR",
        "customer_details": {
            "customer_id": customer_id,
            "customer_phone": customer_phone,
        },
    }
    if customer_email:
        payload["customer_details"]["customer_email"] = customer_email
    if customer_name:
        payload["customer_details"]["customer_name"] = provider_customer_name(customer_name)
    if note:
        payload["order_note"] = note[:200]
    if expires_at:
        payload["order_expiry_time"] = expires_at
    if return_url:
        payload["order_meta"] = {"return_url": return_url}
    return await _call("POST", "/orders", json=payload)


async def get_order(order_id: str) -> dict:
    """What Cashfree says happened to one of our orders.

    ⚠️ THE LEG THAT MAKES THE WEBHOOK OPTIONAL RATHER THAN LOAD-BEARING — the
    same role `payu.verify_payment` played, and worth keeping for the same
    reason. A browser that never came back and a webhook that was never
    configured leave identical evidence: an order with no verdict. This answers
    it.
    """
    return await _call("GET", f"/orders/{order_id}")


# ------------------------------------------------------------- subscriptions


def provider_plan_name(name: str) -> str:
    """Return the restricted name format accepted by Cashfree subscriptions."""
    cleaned = re.sub(r"[^A-Za-z0-9]+", " ", name).strip()
    return cleaned[:100] or "NOKVO Dine Subscription"


def provider_customer_name(name: str) -> str:
    """Return the customer name format accepted by Cashfree."""
    cleaned = re.sub(r"[^A-Za-z0-9.]", "", name)
    return cleaned[:100] or "Customer"


async def create_subscription(
    *,
    subscription_id: str,
    plan_name: str,
    amount_paise: int,
    cycles: int,
    customer_id: str,
    customer_phone: str,
    customer_email: str | None = None,
    customer_name: str | None = None,
    first_charge_time: str | None = None,
    expiry_time: str | None = None,
    return_url: str | None = None,
) -> dict:
    """Register the mandate. Returns the subscription, with a session id.

    ⚠️ **THE AUTHORIZATION AMOUNT IS THE MANDATE CEILING, NOT A CHARGE.** It is
    what the payer approves as the maximum any single debit may take, and it is
    not money that moves now. Setting it to the monthly amount is deliberate:
    §124's plans bill one fixed sum per month and nothing else, so a higher
    ceiling would ask a restaurant to approve headroom this product has no way
    to use.

    ⚠️ `plan_details` IS INLINE RATHER THAN A STORED PLAN OBJECT. Cashfree can
    hold plans of its own, and `app/models/plan.py` already IS the plan
    catalogue — `e41a7c9b8d35` dropped a `plans` TABLE for exactly this reason,
    because a second copy of the pricing sheet is one that drifts from the sheet.
    """
    payload: dict[str, Any] = {
        "subscription_id": subscription_id,
        "customer_details": {
            "customer_id": customer_id,
            "customer_phone": customer_phone,
        },
        "plan_details": {
            "plan_name": provider_plan_name(plan_name),
            "plan_type": "PERIODIC",
            "plan_amount": rupees(amount_paise),
            "plan_currency": "INR",
            # ⚠️ REQUIRED, AND ITS ABSENCE REFUSES EVERY SUBSCRIPTION. Cashfree
            # answers `400 plan_details.plan_max_amount : should not be empty`,
            # so no mandate could be registered and no restaurant onboarded —
            # and nothing upstream could tell that from any other 400. Equal to
            # `plan_amount` for the same reason `authorization_amount` is: these
            # plans bill one fixed sum per month and have no use for headroom.
            "plan_max_amount": rupees(amount_paise),
            "plan_max_cycles": cycles,
            "plan_intervals": 1,
            "plan_interval_type": "MONTH",
        },
        "authorization_details": {
            "authorization_amount": rupees(amount_paise),
            "authorization_amount_refund": True,
        },
    }
    if customer_email:
        payload["customer_details"]["customer_email"] = customer_email
    if customer_name:
        payload["customer_details"]["customer_name"] = provider_customer_name(customer_name)
    if first_charge_time:
        payload["subscription_first_charge_time"] = first_charge_time
    if expiry_time:
        payload["subscription_expiry_time"] = expiry_time
    if return_url:
        payload["subscription_meta"] = {"return_url": return_url}
    return await _call("POST", "/subscriptions", json=payload)


async def get_subscription(subscription_id: str) -> dict:
    return await _call("GET", f"/subscriptions/{subscription_id}")


async def cancel_subscription(subscription_id: str) -> dict:
    """Stop the mandate at Cashfree. No more debits, ever, on this one.

    ⚠️ **THIS IS THE CALL THAT WAS MISSING, AND ITS ABSENCE WAS NOT VISIBLE
    FROM ANYWHERE.** `SubscriptionStatus.cancelled` has existed since the table
    did, `golive.py` reads it and the console renders a "Cancelled" pill — but
    nothing ever wrote it, so nothing ever needed to tell the gateway. README
    §182 gives an owner a button, and a local status change on its own would
    leave the mandate live: the restaurant leaves, and the bank goes on debiting
    them every month for a service they are no longer being given.

    ⚠️ **IRREVERSIBLE AT THE GATEWAY.** Cashfree has no un-cancel; a restaurant
    that changes its mind needs a NEW mandate through `create_subscription`,
    which is why `app/billing/cancellation.py` only calls this once the owner
    has settled the balance and the decision is real.

    ⚠️ **AND IT MUST NOT BE MADE QUIETLY BEST-EFFORT.** `_call` keeps a refusal
    body verbatim and raises; the caller commits nothing until this returns.
    Swallowing the error would record a cancellation locally while the mandate
    kept collecting — the one failure mode this function exists to prevent, and
    the hardest to notice, because everything on our side would look right.
    """
    return await _call(
        "POST",
        f"/subscriptions/{subscription_id}/manage",
        json={"action": "CANCEL"},
    )


async def charge(
    *,
    subscription_id: str,
    payment_id: str,
    amount_paise: int,
    schedule_date: str,
) -> dict:
    """One recurring debit on an authorized mandate.

    ⚠️ **THE PRE-DEBIT NOTIFICATION IS CASHFREE'S, AND ONLY BECAUSE OF THE FLOW
    WE CHOSE.** Cashfree offers two: the merchant-controlled one, where
    `notify-mandate` and `execute-mandate` are separate calls and the 25-hour
    gap between them is ours to honour — and this one, where a single
    `payment_type: CHARGE` hands over both. PayU had no such option, which is
    why `schedule.py` used to own a 48-hour floor and a 30-day ceiling and why
    `pre_debit` existed at all.

    ⚠️ SO THE LEAD TIME STAYS EVEN THOUGH THE CALL IS GONE. Cashfree needs the
    notice to land before `schedule_date`, and `schedule.py` still aims three
    days out. Handing over a date 25 hours away would be inside their floor with
    no room for the notice itself to be retried — the exact argument the old
    `PRE_DEBIT_LEAD` made against sending at exactly 48 hours.

    ⚠️ AND A DEBIT IS IDENTIFIED BY `(subscription_id, payment_id)`, NOT BY A
    BARE ID. `payment_id` is ours, derived per attempt in `schedule.py`, and it
    is what makes a retried tick reuse an attempt rather than raise a second
    charge against the same mandate.
    """
    return await _call(
        "POST",
        "/subscriptions/pay",
        json={
            "subscription_id": subscription_id,
            "payment_id": payment_id,
            "payment_type": "CHARGE",
            "payment_amount": rupees(amount_paise),
            "payment_schedule_date": schedule_date,
        },
    )


async def get_subscription_payments(subscription_id: str) -> dict:
    """Every payment on one mandate — the authorization and every debit."""
    return await _call("GET", f"/subscriptions/{subscription_id}/payments")


def read_payment(body: dict, payment_id: str) -> dict | None:
    """One payment out of a payments reply, or None.

    ⚠️ ABSENCE IS AN EMPTY LIST, NOT A KEY THAT IS MISSING — the same shape of
    trap `payu.NOT_FOUND` documents from the other direction, where PayU
    reported absence as the literal string "Not Found" inside a present key and
    a reader who checked only for the key concluded a transaction existed. Here
    the list simply does not contain it, so the caller gets None and must decide
    rather than being handed a truthy dict.
    """
    rows = body.get("data") if isinstance(body.get("data"), list) else body
    if not isinstance(rows, list):
        return None
    for row in rows:
        if isinstance(row, dict) and str(row.get("payment_id") or "") == payment_id:
            return row
    return None


# ------------------------------------------------- refunds, vendors and splits
#
# ⚠️ **EVERY PATH HERE WAS PROVEN AGAINST THE SANDBOX, NOT READ OFF A PAGE.**
# `/easy-split/vendors` answers `email_missing` to an empty POST and
# `/easy-split/orders/{id}/split` answers `order_not_found` — field and object
# errors, which is how a live route refuses. The paths that do not exist answer
# `"endpoint or method is not valid"`, and four plausible spellings of the split
# endpoint did exactly that. Guessing one would have failed in production with a
# message naming nothing.


async def refund(
    order_id: str, refund_id: str, amount_paise: int, *, note: str = ""
) -> dict:
    """Give a diner their money back. Returns the refund, with its status.

    ⚠️ **`refund_id` IS OURS AND MUST BE DETERMINISTIC.** Cashfree treats it as
    the idempotency key, so deriving it from the order code means a retried
    rejection — a redelivered webhook, a second tap, a reconciler tick — asks
    for the same refund rather than a second one. A random id here is how a
    diner is paid back twice.

    ⚠️ AND A REFUND BEFORE THE SPLIT IS A DIFFERENT THING FROM ONE AFTER IT.
    Cashfree: *"If the refund is initiated before the vendor split is shared,
    Cashfree Payments directly refunds the money to the customer payment
    instrument."* That is the whole reason `orders/service.py` splits on
    ACCEPTANCE rather than at capture — a rejected order has no vendor share to
    claw back, so this call is all there is to it.
    """
    payload: dict[str, Any] = {
        "refund_id": refund_id,
        "refund_amount": rupees(amount_paise),
    }
    if note:
        payload["refund_note"] = note[:200]
    return await _call("POST", f"/orders/{order_id}/refunds", json=payload)


async def get_refund(order_id: str, refund_id: str) -> dict:
    """What Cashfree says became of one refund. The poll leg, as `get_order`."""
    return await _call("GET", f"/orders/{order_id}/refunds/{refund_id}")


async def create_vendor(
    *,
    vendor_id: str,
    name: str,
    email: str,
    phone: str,
    account_number: str,
    ifsc: str,
    account_holder: str,
    pan: str | None = None,
    gstin: str | None = None,
) -> dict:
    """Register a restaurant as a settlement destination.

    ⚠️ **THIS IS THE FIRST THING IN THIS SYSTEM THAT SENDS MONEY OUTWARD.**
    Everything else in `app/billing/` collects. README §73.1 recorded NOKVO
    custody of a restaurant's money as considered and REJECTED, for the Pidge
    wallet; a diner's payment is a different question and §132 decides it
    differently. Read that section before changing anything here.

    ⚠️ `verify_account` IS ON. Cashfree does a penny-drop against the account
    before accepting it, which is the only thing standing between a typo in an
    IFSC and a restaurant's takings going to a stranger. It makes onboarding
    slower and that is the correct trade.
    """
    # ⚠️ ONE OF CASHFREE'S OWN 36 STRINGS, NOT A DESCRIPTION. "Food" is refused
    # with the whole accepted list in the message; this is the entry for a
    # kitchen. Changing it to anything not on that list breaks every onboarding.
    from uuid import NAMESPACE_URL, uuid5

    kyc: dict[str, Any] = {
        "account_type": "BUSINESS",
        "business_type": "Food and Beverages",
    }
    if pan:
        kyc["pan"] = pan
    if gstin:
        kyc["gst"] = gstin
    return await _call(
        "POST",
        "/easy-split/vendors",
        idempotency_key=str(uuid5(NAMESPACE_URL, f"nokvo:vendor:{vendor_id}")),
        json={
            "vendor_id": vendor_id,
            "status": "ACTIVE",
            "name": name[:100],
            "email": email,
            "phone": phone,
            "verify_account": True,
            "dashboard_access": False,
            "bank": {
                "account_number": account_number,
                "account_holder": account_holder[:100],
                "ifsc": ifsc,
            },
            "kyc_details": kyc,
        },
    )


#: A vendor that may actually be settled to.
#:
#: ⚠️ **A NEWLY CREATED VENDOR IS NOT ONE.** Measured against the sandbox: a
#: successful `create_vendor` returns `IN_BANK_VALIDATION`, not `ACTIVE` — the
#: penny-drop runs asynchronously and takes as long as it takes. So onboarding
#: cannot treat a 200 from `create_vendor` as "this kitchen can be paid", and
#: checkout must read the CURRENT status rather than the fact a row exists.
#:
#: The failure this prevents is the expensive one: collecting a diner's money
#: for a restaurant whose account was never validated, and discovering it at
#: settlement rather than at checkout.
VENDOR_ACTIVE = "ACTIVE"


async def get_vendor(vendor_id: str) -> dict:
    return await _call("GET", f"/easy-split/vendors/{vendor_id}")


async def vendor_ready(vendor_id: str) -> bool:
    """Can this restaurant be settled to right now? Fails closed on anything."""
    try:
        return str((await get_vendor(vendor_id)).get("status") or "") == VENDOR_ACTIVE
    except CashfreeError:
        log.warning("could not read vendor %s; treating as not ready", vendor_id)
        return False


async def split_order(order_id: str, *, vendor_id: str, vendor_paise: int) -> dict:
    """Send the restaurant's share on, keeping NOKVO's fee as the remainder.

    ⚠️ **THE REMAINDER IS THE COMMISSION, AND IT IS NEVER SENT EXPLICITLY.**
    Cashfree refuses a split totalling more than the order and settles whatever
    is left to the platform merchant. So this splits ONLY the restaurant's share
    — `total_paise − service_paise`, per `payments.restaurant_share_paise` — and
    the fee in `orders.service_paise` stays with NOKVO by arithmetic rather
    than by a second entry that could disagree with the first.

    ⚠️ **THAT SUBTRACTION, NOT `subtotal + tax + delivery`, AND SINCE THE FEE
    SWITCH THEY ARE NOT THE SAME SUM.** A kitchen with
    `fee_borne_by_restaurant` set is not billing its diners the fee, so the
    total never contained it — and the share is therefore `subtotal + tax +
    delivery − fee`. Re-adding the parts here would send that kitchen a fee it
    never collected, out of NOKVO's own merchant balance.

    ⚠️ **AND `fee` IS THAT ORDER'S OWN**, which since §187 is ₹7.50 on a
    delivery and ₹5 on a collection. Reading it off the row rather than from a
    constant is why this split needed no change when the second figure arrived.

    ⚠️ `disable_split` CLOSES THE ORDER TO FURTHER SPLITS. One order is settled
    once; leaving it open means a retry could split the same money twice.

    ⚠️ AND CASHFREE WANTS ~2 MINUTES AFTER THE PAYMENT BEFORE THIS IS CALLED.
    The caller schedules it; calling it on the payment webhook itself is too
    early and is refused.
    """
    return await _call(
        "POST",
        f"/easy-split/orders/{order_id}/split",
        json={
            "split": [{"vendor_id": vendor_id, "amount": rupees(vendor_paise)}],
            "disable_split": True,
        },
    )


# -------------------------------------------------------------- the webhook


def verify_webhook(raw_body: bytes, timestamp: str, signature: str) -> bool:
    """Is this webhook Cashfree's? Fails closed on anything unset or malformed.

    ⚠️ **`raw_body` IS `bytes` AND THERE IS NO OVERLOAD THAT TAKES A DICT.** The
    signature covers the exact bytes Cashfree sent. Verifying a re-serialized
    payload passes every local test — `json.dumps` of a dict we just built
    round-trips perfectly — and rejects every live webhook, because Python's
    separators, key order and unicode escaping are not Cashfree's. Typing this
    parameter as `bytes` is the cheapest way to make that mistake impossible to
    write.

    ⚠️ AND AN UNSET SECRET IS `False`, NEVER `True`. What this attests to is
    whether a restaurant has paid and may trade. `payu.verify_response` failed
    closed on an unset salt and the reasoning is unchanged by the gateway.
    """
    secret = settings.cashfree_webhook_secret
    if not secret or not timestamp or not signature:
        log.warning("refusing a Cashfree webhook: signature, timestamp or secret unset")
        return False

    digest = hmac.new(
        secret.encode(),
        timestamp.encode() + raw_body,
        hashlib.sha256,
    ).digest()
    expected = base64.b64encode(digest).decode()

    # Constant time, like every other credential comparison in this codebase.
    if not hmac.compare_digest(expected, signature):
        log.warning("refusing a Cashfree webhook: signature mismatch")
        return False
    return True
