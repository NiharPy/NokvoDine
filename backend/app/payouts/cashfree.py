"""Cashfree Payouts: registering a beneficiary and sending it money.

⚠️ **THIS IS A DIFFERENT PRODUCT FROM `app/billing/cashfree.py`, AND THE ONLY
THING THEY SHARE IS A VENDOR.** That one collects from a diner; this one sends
money to a restaurant's bank account. Separate activation, separate client id
and secret, a separate host, and usually an IP allow-list the sending server has
to be registered in. The one thing deliberately imported from it is `rupees` —
§5 says exactly one place converts paise to the number a gateway wants, and a
second copy here would be the one that rounds differently.

⚠️ **EVERY CONTRACT BELOW IS UNVERIFIED.** No Payouts credentials exist on any
NOKVO deployment, so unlike `app/delivery/pidge.py` — whose header is a list of
things it MEASURED — nothing here has been sent to a live endpoint. That is
stated rather than implied, because the failure mode is a queued batch that
cannot be released and an operator who cannot tell whether the problem is the
code, the credential or the allow-list.

Three things reduce what that costs:

  * the refusal body is kept VERBATIM and surfaced to whoever has to act on it,
    the rule `billing/cashfree.py:_call` already states;
  * a SUCCESS whose shape we did not expect is logged by its KEYS, the same
    instrument `app/api/delivery.py:_shape` uses, so the first real call teaches
    us what it actually returns rather than failing on an attribute;
  * `transfer` is idempotent on OUR id, so a call whose answer we never saw can
    be repeated without paying twice.

⚠️ **AND THE AUTH SHAPE IS THE LIKELIEST THING TO BE WRONG.** Cashfree has
shipped two: an older two-step where `/payout/v1/authorize` exchanges the client
pair for a short-lived bearer token, and a newer one where the pair goes on
every request as headers, exactly as Payments does. The newer form is used here
because it matches the client next door and needs no token cache; if the account
is provisioned for the older one the symptom is a 401 on the first call, and
`authorize` below is the documented path to add.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.billing.cashfree import CashfreeError, NotConfigured, rupees
from app.core.config import settings

log = logging.getLogger("nokvo.payouts.cashfree")

#: ⚠️ NOT THE PAYMENTS HOST. `api.cashfree.com` answers Payments; a transfer
#: sent there is a 404 that reads like a wrong path rather than a wrong product.
BASE = {
    "production": "https://payout-api.cashfree.com",
    "sandbox": "https://payout-gamma.cashfree.com",
}

API_VERSION = "2024-01-01"

#: What we expect back. A body missing these is not necessarily a failure — it
#: is a contract we have not seen, which is worth one log line rather than an
#: exception.
_TRANSFER_KEYS = frozenset({"transfer_id", "transferId", "cf_transfer_id", "status"})


def configured() -> bool:
    return bool(
        settings.cashfree_payout_client_id and settings.cashfree_payout_client_secret
    )


def base_url() -> str:
    return BASE[settings.cashfree_payout_mode]


def _headers() -> dict[str, str]:
    if not configured():
        raise NotConfigured(
            "CASHFREE_PAYOUT_CLIENT_ID / CASHFREE_PAYOUT_CLIENT_SECRET are unset"
        )
    return {
        "x-client-id": settings.cashfree_payout_client_id,
        "x-client-secret": settings.cashfree_payout_client_secret,
        "x-api-version": API_VERSION,
        "Content-Type": "application/json",
    }


def _shape(value: Any, *, depth: int = 4) -> Any:
    """A response's KEYS and value types. Never its contents.

    Same instrument as `app/api/delivery.py:_shape`, here because a payout
    response names a bank account and an amount. What identifies an unexpected
    contract is the field names; the values are somebody's account details.
    """
    if depth <= 0:
        return "…"
    if isinstance(value, dict):
        return {
            str(k): _shape(v, depth=depth - 1) for k, v in list(value.items())[:30]
        }
    if isinstance(value, list):
        return [_shape(value[0], depth=depth - 1), "…"] if value else []
    return type(value).__name__


async def _call(method: str, path: str, *, json: dict | None = None) -> dict:
    """One authenticated call. Never raises anything but `CashfreeError`.

    ⚠️ THE REFUSAL BODY IS KEPT VERBATIM, and for payouts that matters more than
    it does for payments: "beneficiary not found", "IP not whitelisted" and
    "insufficient balance" need three completely different people to do three
    completely different things, and a paraphrase loses which.
    """
    url = f"{base_url()}{path}"
    try:
        async with httpx.AsyncClient(timeout=30.0) as http:
            response = await http.request(
                method, url, headers=_headers(), json=json
            )
    except httpx.HTTPError as exc:
        # No status: the call never landed, so retrying is exactly right — the
        # distinction `CashfreeError.status_code` exists to preserve.
        raise CashfreeError(f"could not reach Cashfree Payouts: {exc}") from exc

    try:
        body = response.json()
    except ValueError:
        detail = response.text[:300]
        log.error("Payouts answered %s %s with non-JSON: %s", method, path, detail)
        raise CashfreeError(detail or "Cashfree Payouts returned an empty body")

    if response.status_code >= 400:
        detail = str(body.get("message") or body.get("error") or body)[:300]
        log.error(
            "Payouts refused %s %s (%s): %s",
            method, path, response.status_code, detail,
        )
        raise CashfreeError(detail, status_code=response.status_code)

    return body if isinstance(body, dict) else {"data": body}


async def upsert_beneficiary(
    *,
    beneficiary_id: str,
    name: str,
    account_number: str,
    ifsc: str,
    email: str | None = None,
    phone: str | None = None,
) -> str:
    """Register where a restaurant's money goes. Returns the beneficiary id.

    ⚠️ **IDEMPOTENT ON OUR ID, AND AN "ALREADY EXISTS" IS A SUCCESS.** Cashfree
    refuses a duplicate beneficiary rather than updating it, so a re-run after a
    dropped response must not read that refusal as a failure — the desired state
    is exactly what the refusal describes.

    ⚠️ AND CHANGING BANK DETAILS IS NOT AN UPDATE. A beneficiary's account
    cannot be edited in place; the replacement is a new id, which is why
    `restaurants.cashfree_beneficiary_id` is a column rather than a derivation —
    yesterday's transfer must keep naming yesterday's destination.
    """
    payload: dict[str, Any] = {
        "beneficiary_id": beneficiary_id,
        "beneficiary_name": name,
        "beneficiary_instrument_details": {
            "bank_account_number": account_number,
            "bank_ifsc": ifsc,
        },
    }
    contact = {k: v for k, v in (("beneficiary_email", email),
                                ("beneficiary_phone", phone)) if v}
    if contact:
        payload["beneficiary_contact_details"] = contact

    try:
        body = await _call("POST", "/payout/beneficiary", json=payload)
    except CashfreeError as exc:
        if _already_exists(exc):
            log.info("payout beneficiary %s already registered", beneficiary_id)
            return beneficiary_id
        raise

    returned = str(body.get("beneficiary_id") or beneficiary_id)
    if returned != beneficiary_id:
        # Not an error — but worth knowing, because every later transfer names
        # whichever id we stored.
        log.info(
            "payout beneficiary id came back as %s, not %s",
            returned, beneficiary_id,
        )
    return returned


def _already_exists(exc: CashfreeError) -> bool:
    text = str(exc).lower()
    return "already exist" in text or "duplicate" in text


async def transfer(
    *, transfer_id: str, beneficiary_id: str, amount_paise: int, remarks: str = ""
) -> dict:
    """Send money. `transfer_id` is OUR id and the idempotency key.

    ⚠️ **A REPEATED CALL WITH THE SAME `transfer_id` MUST NOT PAY TWICE**, which
    is the entire reason `payouts.transfer_id` is stored on the row and reused
    on a retry rather than minted per attempt. This is the one call in the
    system where getting that wrong costs real money rather than a bad row.
    """
    body = await _call(
        "POST",
        "/payout/transfers",
        json={
            "transfer_id": transfer_id,
            "transfer_amount": rupees(amount_paise),
            "transfer_mode": "banktransfer",
            "beneficiary_details": {"beneficiary_id": beneficiary_id},
            "transfer_remarks": remarks[:70] or "NOKVO settlement",
        },
    )
    if not _TRANSFER_KEYS & set(body):
        log.info(
            "payout transfer answered a shape we did not expect: %s", _shape(body)
        )
    return body


async def transfer_status(transfer_id: str) -> dict:
    """What happened to one transfer. Read-only, safe to poll."""
    return await _call(
        "GET", f"/payout/transfers?transfer_id={transfer_id}"
    )


def settled(body: dict) -> bool | None:
    """True paid, False failed, None still moving.

    ⚠️ **NONE IS NOT FALSE.** A transfer in flight read as failed would put its
    orders back in the owed pool and let a second batch pay them again — the one
    mistake this whole module is arranged to prevent. Anything unrecognised is
    therefore "still moving", which is the answer that costs a wait rather than
    a duplicate payment.
    """
    status = str(
        body.get("status") or (body.get("data") or {}).get("status") or ""
    ).upper()
    if status in {"SUCCESS", "COMPLETED", "PAID"}:
        return True
    if status in {"FAILED", "REJECTED", "REVERSED", "CANCELLED"}:
        return False
    if status:
        log.info("payout transfer status not recognised: %r", status)
    return None
