"""Razorpay: creating an order, and proving what comes back is theirs.

TWO THINGS HAPPEN HERE AND THEY ARE NOT SYMMETRICAL.

`create_order` is an outbound call we make and can retry. `verify` is a
decision about money somebody else is telling us arrived, and it is the only
thing standing between an open URL and a wallet full of imaginary rupees.

⚠️ THE WEBHOOK IS THE SOURCE OF TRUTH; THE BROWSER IS NOT. Razorpay's checkout
hands the page a payment id and a signature, and the page then POSTs them
wherever we said. A page can send whatever it likes — a different amount, a
different order, a signature copied from a real payment of ₹1. So the browser
callback exists only to refresh the console; it never credits. This is README
§42's lesson in a more expensive form: an acknowledgement is not evidence.

⚠️ AND AN UNSET SECRET REFUSES EVERYTHING. `app/api/delivery.py` lets an unset
Uber secret through because a path token is still checked there; here there is
no second credential and the endpoint moves money, so unset is not "checking is
off", it is "this endpoint tops up any wallet for anyone who finds the URL".
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import logging
from dataclasses import dataclass

import httpx

from app.core.config import settings

log = logging.getLogger("nokvo.wallet.razorpay")

API = "https://api.razorpay.com/v1"

#: What a captured payment event is called. Razorpay sends several events per
#: payment; this is the only one that means the money is ours.
CAPTURED = "payment.captured"
FAILED = "payment.failed"


class RazorpayError(RuntimeError):
    """Razorpay refused, or is not configured."""


class NotConfigured(RazorpayError):
    """No keys on this deployment. Never reaches a restaurant as a stack trace."""


@dataclass(frozen=True, slots=True)
class Captured:
    """One verified payment, reduced to what the ledger needs."""

    payment_id: str
    order_id: str
    amount_paise: int


def configured() -> bool:
    return bool(settings.razorpay_key_id and settings.razorpay_key_secret)


def _auth() -> str:
    raw = f"{settings.razorpay_key_id}:{settings.razorpay_key_secret}".encode()
    return "Basic " + base64.b64encode(raw).decode()


async def create_order(
    amount_paise: int, *, receipt: str, restaurant_id: int
) -> str:
    """Ask Razorpay for an order id. Returns it, and nothing else.

    ⚠️ THE AMOUNT IS FIXED HERE, SERVER-SIDE, AND NEVER READ BACK FROM THE
    BROWSER. Checkout is opened against this order, so the amount the diner —
    the restaurant — is charged is the one we set, not one a page proposed.

    `notes.restaurant_id` travels to the webhook and back, which is a
    convenience for debugging only: the authoritative attribution is our own
    `wallet_topups` row, looked up by order id. A payload field is a payload
    field even when the signature proves who sent it.
    """
    if not configured():
        raise NotConfigured("RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET are unset")
    if amount_paise <= 0:
        raise RazorpayError("a top-up must be a positive amount")

    payload = {
        "amount": amount_paise,
        "currency": "INR",
        "receipt": receipt,
        "notes": {"restaurant_id": str(restaurant_id)},
    }

    try:
        async with httpx.AsyncClient(timeout=15.0) as http:
            response = await http.post(
                f"{API}/orders",
                json=payload,
                headers={"Authorization": _auth()},
            )
    except httpx.HTTPError as exc:
        raise RazorpayError(f"could not reach Razorpay: {exc}") from exc

    if response.status_code >= 400:
        # Razorpay puts the reason in the body and it is addressed to whoever
        # has to fix it — a disabled account, a bad key, an amount below their
        # own floor. Kept verbatim, for `login_codes.last_error`'s reason.
        detail = response.text[:300]
        log.error("razorpay refused an order (%s): %s", response.status_code, detail)
        raise RazorpayError(detail)

    order_id = (response.json() or {}).get("id")
    if not order_id:
        raise RazorpayError("Razorpay returned an order with no id")
    return str(order_id)


def verify(raw: bytes, signature: str | None) -> bool:
    """Whether this body is genuinely Razorpay's.

    HMAC-SHA256 of the RAW BODY with the webhook secret, hex, compared in
    constant time.

    ⚠️ THE RAW BODY, NOT A RE-SERIALISED DICT. `json.dumps(json.loads(x))` is
    not `x` — key order, spacing and unicode escaping all move — and a
    signature computed over the round-trip fails for reasons nobody can see in
    a log. The route reads `await request.body()` once and passes it here
    untouched, exactly as `app/api/delivery.py:_signed` does.
    """
    if not settings.razorpay_webhook_secret:
        # ⚠️ FAIL CLOSED. See the module docstring: there is no second
        # credential on this route and it credits money.
        log.error("razorpay_webhook_secret is unset; refusing every webhook")
        return False
    if not signature:
        log.warning("rejected razorpay webhook: signature header missing")
        return False

    expected = hmac.new(
        settings.razorpay_webhook_secret.encode(), raw, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, signature.strip()):
        log.warning("rejected razorpay webhook: signature mismatch")
        return False
    return True


def read_capture(payload: dict) -> Captured | None:
    """The payment out of a `payment.captured` body, or None.

    Returns None for every other event rather than raising: Razorpay sends
    `payment.authorized`, `order.paid` and others to the same endpoint, and a
    handler that treats an event it does not act on as an error would turn
    normal traffic into a log full of exceptions — and, because it would not
    return 200, into retries forever.
    """
    if payload.get("event") != CAPTURED:
        return None

    entity = (
        ((payload.get("payload") or {}).get("payment") or {}).get("entity") or {}
    )
    payment_id = entity.get("id")
    order_id = entity.get("order_id")
    amount = entity.get("amount")

    if not (payment_id and order_id and isinstance(amount, int) and amount > 0):
        log.warning("razorpay capture missing id, order or amount; ignoring")
        return None

    return Captured(
        payment_id=str(payment_id), order_id=str(order_id), amount_paise=amount
    )
