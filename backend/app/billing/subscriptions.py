"""Razorpay Subscriptions: creating one, and reading what happened to it.

Extends `app/wallet/razorpay.py` rather than restating it — the auth header, the
signature check and the "keep Razorpay's own words" error handling are already
there and already tested, and a second copy would drift.

⚠️ A SUBSCRIPTION IS NOT A PAYMENT, AND THE DIFFERENCE IS THE WHOLE MODULE. A
wallet top-up is a one-shot charge that either lands or does not, inside one
request the restaurant is watching. A subscription is a standing instruction the
OWNER approves on their own phone, minutes or a day later, and then charges
monthly for a year without anybody watching. Nothing here can be modelled as
"call the API and see what it returns".

⚠️ SO NOTHING HERE TREATS A RESPONSE AS PROOF OF PAYMENT. Creating a
subscription returns an id and a link; it does not mean money moved. Only
`subscription.charged`, arriving at the webhook with a valid signature over the
raw body, means that — the same rule the wallet already follows, restated
because the temptation is stronger here: the create call comes back with a
`status` field that reads like an answer and is not one.
"""

from __future__ import annotations

import logging

import httpx

from app.core.config import settings
from app.wallet.razorpay import API, NotConfigured, RazorpayError, _auth, configured

log = logging.getLogger("nokvo.billing")

#: The events that move a subscription's status. Anything else is ignored
#: rather than guessed at — Razorpay sends a good deal more than this, and
#: reacting to an event nobody has reasoned about is how a kitchen gets
#: switched off by a notification.
CHARGED = "subscription.charged"
HALTED = "subscription.halted"
PENDING = "subscription.pending"
CANCELLED = "subscription.cancelled"
ACTIVATED = "subscription.activated"

HANDLED = (CHARGED, HALTED, PENDING, CANCELLED, ACTIVATED)


async def _call(method: str, path: str, payload: dict | None = None) -> dict:
    if not configured():
        raise NotConfigured("RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET are unset")
    try:
        async with httpx.AsyncClient(timeout=20.0) as http:
            response = await http.request(
                method,
                f"{API}{path}",
                json=payload,
                headers={"Authorization": _auth()},
            )
    except httpx.HTTPError as exc:
        raise RazorpayError(f"could not reach Razorpay: {exc}") from exc

    if response.status_code >= 400:
        # Razorpay's own words, kept: they are addressed to whoever has to fix
        # it, and paraphrasing loses the only useful part.
        detail = response.text[:300]
        log.error("razorpay refused %s %s (%s): %s", method, path, response.status_code, detail)
        raise RazorpayError(detail)
    return response.json() or {}


# ------------------------------------------------------------------- plans


async def find_plan(code: str) -> dict | None:
    """The Razorpay plan whose notes name this plan code, if one exists.

    ⚠️ MATCHED ON `notes.nokvo_plan_code`, NOT ON THE NAME. A display name is
    editable in Razorpay's dashboard by anybody with access, and matching on it
    means somebody tidying up a label silently detaches a live plan from the
    code that bills against it.
    """
    page = await _call("GET", "/plans?count=100")
    for item in page.get("items", []):
        if (item.get("notes") or {}).get("nokvo_plan_code") == code:
            return item
    return None


async def create_plan(*, code: str, label: str, amount_paise: int) -> dict:
    """A monthly plan at Razorpay, created once per environment.

    ⚠️ `period=monthly` FOR EVERY TERM, INCLUDING THE 12-MONTH ONE. The pricing
    sheet is explicit — "payment is made monthly on the 1st. No full upfront
    payment required" — so a 12-month plan is twelve monthly charges, not one
    annual charge. Creating it as `yearly` would bill ₹90,000 in one go to
    somebody who agreed to ₹7,500 a month, which is the worst possible way to
    discover a modelling mistake.
    """
    return await _call(
        "POST",
        "/plans",
        {
            "period": "monthly",
            "interval": 1,
            "item": {
                "name": f"NOKVO Dine — {label}",
                "amount": amount_paise,
                "currency": "INR",
            },
            "notes": {"nokvo_plan_code": code},
        },
    )


async def get_plan(plan_id: str) -> dict:
    """One plan by id. Used at startup to verify a stored id still exists."""
    return await _call("GET", f"/plans/{plan_id}")


# ----------------------------------------------------------- subscriptions


async def create_subscription(
    *, plan_id: str, months: int, restaurant_id: int, notify_phone: str | None
) -> dict:
    """A standing instruction for one restaurant. Returns Razorpay's object.

    ⚠️ `total_count` IS THE TERM, AND IT IS WHAT MAKES THE COMMITMENT REAL. A
    3-month plan is three charges; a 12-month plan is twelve. Leaving it open
    would bill a restaurant forever, past a term they agreed would end.

    ⚠️ AND THE RETURNED `short_url` IS WHERE THE OWNER APPROVES THE MANDATE. It
    goes to THEIR phone, not the rep's laptop — a UPI mandate is authorised in
    the owner's own UPI app, and there is no version of this where somebody else
    can do it for them.
    """
    payload: dict = {
        "plan_id": plan_id,
        "total_count": months,
        "customer_notify": 1,
        "notes": {"restaurant_id": str(restaurant_id)},
    }
    if notify_phone:
        payload["notify_info"] = {"notify_phone": notify_phone}
    return await _call("POST", "/subscriptions", payload)


async def get_subscription(subscription_id: str) -> dict:
    return await _call("GET", f"/subscriptions/{subscription_id}")


async def cancel_subscription(subscription_id: str, *, at_cycle_end: bool = True) -> dict:
    """Stop charging.

    ⚠️ AT THE CYCLE END BY DEFAULT. A restaurant that cancels has already paid
    for the month it is in; ending immediately would take service away that was
    paid for, which is a refund conversation nobody wanted to have.
    """
    return await _call(
        "POST",
        f"/subscriptions/{subscription_id}/cancel",
        {"cancel_at_cycle_end": 1 if at_cycle_end else 0},
    )


def read_event(payload: dict) -> tuple[str, dict] | None:
    """The event name and its subscription entity, or None if we ignore it.

    ⚠️ RETURNS None FOR ANYTHING UNHANDLED RATHER THAN GUESSING. Razorpay sends
    many events; reacting to one nobody has reasoned about is how a working
    kitchen gets switched off by a notification.
    """
    event = payload.get("event")
    if event not in HANDLED:
        return None
    entity = (
        payload.get("payload", {}).get("subscription", {}).get("entity")
    )
    if not entity or not entity.get("id"):
        return None
    return event, entity
