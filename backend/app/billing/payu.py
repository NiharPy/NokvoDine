"""PayU: signing what we send, and proving what comes back is theirs.

⚠️ THIS IS THE WHOLE SECURITY SURFACE OF SUBSCRIPTION BILLING, AND IT IS ONE
MODULE ON PURPOSE. PayU does not sign with an HMAC over a request body the way
Razorpay does. It hashes a PIPE-DELIMITED LIST OF FIELDS IN A FIXED ORDER with a
shared salt, and the same salt verifies the response. A second copy of that
field order — in a test helper, in a route, anywhere — is a copy that will drift,
and the symptom of drift is a rejected payment with an error message that names
no field.

THREE THINGS HAPPEN HERE AND THEY ARE NOT SYMMETRICAL.

    checkout_params   signs a form THE BROWSER posts. No network call at all.
    pre_debit / si_transaction / verify_payment   outbound, retryable.
    verify_response   a decision about money somebody else says arrived.

⚠️ `checkout_params` MAKES NO NETWORK CALL, WHICH IS STRICTLY BETTER THAN THE
DESIGN IT REPLACES. Razorpay needed a round trip to mint a `short_url` before an
owner could be sent anywhere, so a Razorpay outage could fail an onboarding.
Hosted checkout means the browser is the client: we sign a form, and a PayU
outage becomes a payment the owner retries rather than a restaurant that could
not be created.

⚠️ AND AN UNSET SALT REFUSES EVERYTHING. `app/api/delivery.py` lets an unset
Uber secret through because a path token still stands there. Here the salt is
the only thing distinguishing PayU's word from anybody else's, and what it
attests to is whether a restaurant has paid and may therefore trade. So unset is
not "checking is off" — it is "this deployment marks any restaurant paid for
anyone who finds the URL". `app/wallet/razorpay.py` makes the same argument
about the same class of endpoint.

MONEY ON THE WIRE

⚠️ PayU SPEAKS RUPEE DECIMAL STRINGS AND THE HASH COVERS THE STRING, NOT THE
NUMBER. README §5 is absolute that amounts are integer paise everywhere in state
and on our own wire, so exactly one place converts — `amount_field` — and it
does it with integer arithmetic. `str(paise / 100)` produces `"7500.0"`, which
is a DIFFERENT STRING from `"7500.00"`, hashes differently, and is refused by
PayU with a message that says nothing about a decimal place. The same string
object then goes into both the hash and the form field.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
from collections.abc import Mapping, Sequence
from datetime import date

import httpx

from app.core.config import settings

log = logging.getLogger("nokvo.billing.payu")

#: Where the browser posts the signed checkout form.
#:
#: ⚠️ CHOSEN BY `payu_mode`, NEVER SNIFFED FROM THE KEY. A key-prefix heuristic
#: is how a live key ends up posting to the test host and looking like it
#: worked; `app/core/deployment.py` refuses to boot on a mismatch rather than
#: letting this module guess.
CHECKOUT = {
    "test": "https://test.payu.in/_payment",
    "live": "https://secure.payu.in/_payment",
}

#: Where the standing-instruction commands go. Note the LIVE host is
#: `info.payu.in`, not `secure.payu.in` — a detail worth stating because the
#: two are easy to conflate and the wrong one 404s.
POSTSERVICE = {
    "test": "https://test.payu.in/merchant/postservice.php?form=2",
    "live": "https://info.payu.in/merchant/postservice.php?form=2",
}

#: PayU's hosted-checkout contract for a standing instruction.
API_VERSION = "7"

#: What `payment_source` reads on a successfully registered mandate. The field
#: is how a consent transaction is told apart from an ordinary one-off payment
#: that happened to succeed.
MANDATE_REGISTERED = "sist"

#: The five `udf` slots PayU echoes back.
#:
#: ⚠️ THEY STAY EMPTY, AND THAT IS A DECISION RATHER THAN AN OMISSION. Every one
#: appears in BOTH hash chains — forwards in the request, REVERSED in the
#: response — and must be echoed back byte-exact or verification fails. Identity
#: is already carried by `txnid`, which we generate and store, so a udf would buy
#: nothing and cost two more chances to get an order wrong.
_UDFS = ("", "", "", "", "")

#: The five slots for udf6–udf10, which PayU reserves and never returns.
_RESERVED = ("", "", "", "", "")


class PayUError(RuntimeError):
    """PayU refused, or is not configured."""


class NotConfigured(PayUError):
    """No credentials on this deployment. Never reaches a restaurant."""


def configured() -> bool:
    return bool(settings.payu_key and settings.payu_salt)


def checkout_url() -> str:
    return CHECKOUT[settings.payu_mode]


def amount_field(paise: int) -> str:
    """`750_000` -> `"7500.00"`. The only paise-to-PayU conversion there is.

    ⚠️ INTEGER ARITHMETIC, AND NEVER `paise / 100`. Float division gives
    `7500.0`, whose string is one character short of what PayU hashed, and the
    refusal it earns does not mention the decimal. `divmod` cannot produce a
    representation error.

    Always two decimal places, because `"7500.0"` and `"7500.00"` are different
    strings to a hash function even though they are the same amount to a human.
    """
    if not isinstance(paise, int) or isinstance(paise, bool):
        raise PayUError(f"an amount must be integer paise, got {type(paise).__name__}")
    if paise < 0:
        raise PayUError("an amount cannot be negative")
    whole, frac = divmod(paise, 100)
    return f"{whole}.{frac:02d}"


def _sha512(parts: Sequence[str]) -> str:
    return hashlib.sha512("|".join(parts).encode()).hexdigest()


def si_details(
    *, amount_paise: int, start: date, end: date, cycle: str = "MONTHLY"
) -> str:
    """The recurrence, as the exact JSON string that gets hashed and posted.

    ⚠️ RETURNS A STRING, NOT A DICT, AND THE CALLER MUST PASS THIS SAME STRING
    TO BOTH THE HASH AND THE FORM. This is `app/wallet/razorpay.py`'s "the raw
    body, not a re-serialised dict" warning in PayU's dialect:
    `json.dumps(json.loads(x))` is not `x` — key order, spacing and escaping all
    move — so a form field re-serialised from a parsed copy hashes differently
    from what was signed, and fails for a reason invisible in a log.

    `separators` is explicit because Python's default puts a space after every
    colon and comma, and a space inside the hashed string is as significant as a
    digit.
    """
    return json.dumps(
        {
            "billingAmount": amount_field(amount_paise),
            "billingCurrency": "INR",
            "billingCycle": cycle,
            "billingInterval": 1,
            "paymentStartDate": start.isoformat(),
            "paymentEndDate": end.isoformat(),
        },
        separators=(",", ":"),
    )


def request_hash(fields: Mapping[str, str], details: str) -> str:
    """The consent-transaction hash.

        key|txnid|amount|productinfo|firstname|email
           |udf1|udf2|udf3|udf4|udf5|||||| si_details |SALT

    The six pipes after `udf5` are the five reserved udf6–udf10 slots. Getting
    that count wrong is the single most common PayU integration failure, so the
    list is built from named tuples rather than typed out, and
    `tests/billing/test_payu_hash.py` pins it against a vector computed by hand.
    """
    if not configured():
        raise NotConfigured("PAYU_KEY / PAYU_SALT are unset")
    return _sha512(
        [
            settings.payu_key,
            fields["txnid"],
            fields["amount"],
            fields["productinfo"],
            fields["firstname"],
            fields["email"],
            *_UDFS,
            *_RESERVED,
            details,
            settings.payu_salt,
        ]
    )


def oneoff_request_hash(fields: Mapping[str, str]) -> str:
    """The hash for a ONE-OFF payment — no standing instruction.

        key|txnid|amount|productinfo|firstname|email
           |udf1|udf2|udf3|udf4|udf5|||||| SALT

    ⚠️ **THE SAME CHAIN AS `request_hash` MINUS `si_details`, AND NOTHING
    ELSE.** The six pipes after `udf5` are still the five reserved udf6–udf10
    slots and still have to be there; dropping them along with the details is
    the mistake that makes this look like it should work and fail with a
    refusal that does not say why. `tests/marketing/test_payu_oneoff.py` pins
    it against a vector computed by hand, exactly as its sibling is pinned.
    """
    if not configured():
        raise NotConfigured("PAYU_KEY / PAYU_SALT are unset")
    return _sha512(
        [
            settings.payu_key,
            fields["txnid"],
            fields["amount"],
            fields["productinfo"],
            fields["firstname"],
            fields["email"],
            *_UDFS,
            *_RESERVED,
            settings.payu_salt,
        ]
    )


def oneoff_checkout_params(
    *,
    txnid: str,
    amount_paise: int,
    productinfo: str,
    firstname: str,
    email: str,
    phone: str,
    surl: str,
    furl: str,
) -> dict[str, str]:
    """A single payment, signed. No mandate, no recurring anything.

    ⚠️ **`checkout_params` ABOVE CANNOT BE REUSED FOR THIS.** It hardcodes
    `"si": "1"`, which tells PayU to register a STANDING INSTRUCTION — a
    twelve-month mandate against the payer's card or account — and folds
    `si_details` into the hash. A restaurant buying one campaign has not agreed
    to any of that, and the §124 warning about a test gateway that "can charge a
    real card and register a real twelve-month mandate against a real owner"
    describes precisely what reusing it would do here.

    ⚠️ AND THE RETURNED DICT IS EXACTLY WHAT MUST BE POSTED — every key, no
    extras, no reordering. The hash covers these values, so a page that adds a
    helpful field invalidates it and PayU's refusal will not say which.
    """
    if not configured():
        raise NotConfigured("PAYU_KEY / PAYU_SALT are unset")

    fields = {
        "key": settings.payu_key,
        "txnid": txnid,
        # The same string goes into the hash and the form. Converted once.
        "amount": amount_field(amount_paise),
        "productinfo": productinfo[:100],
        "firstname": firstname[:60],
        "email": email[:50],
        "phone": phone[:50],
        "surl": surl,
        "furl": furl,
        "api_version": API_VERSION,
    }
    fields["hash"] = oneoff_request_hash(fields)
    return fields


def _response_candidates(fields: Mapping[str, str]) -> list[list[str]]:
    """Every reverse chain PayU might have used, most specific first.

    ⚠️ WE TRY ALL OF THEM RATHER THAN PREDICTING ONE, AND THAT WEAKENS NOTHING.
    PayU documents four shapes: the plain one, one with `additional_charges`
    prepended, one with `splitInfo` inserted after `status`, and one with both.
    Which arrives depends on fields we do not always control, so a verifier that
    knows only the plain chain REJECTS REAL PAYMENTS — and the failure looks
    identical to a forgery, which is the worst possible way to be wrong.

    The secret is the salt. The variant set is public, and enumerating public
    structure costs no security: an attacker who cannot compute any of the four
    hashes cannot compute four of them either.
    """
    tail = [
        fields.get("email", ""),
        fields.get("firstname", ""),
        fields.get("productinfo", ""),
        fields.get("amount", ""),
        fields.get("txnid", ""),
        settings.payu_key,
    ]
    # ⚠️ REVERSED. udf5 first and udf1 last, the mirror of the request chain.
    udfs_reversed = [fields.get(f"udf{n}", "") for n in (5, 4, 3, 2, 1)]
    status = fields.get("status", "")
    extra = fields.get("additional_charges")
    split = fields.get("splitInfo")

    def chain(*, with_split: bool, with_extra: bool) -> list[str]:
        parts: list[str] = []
        if with_extra:
            parts.append(extra or "")
        parts.append(settings.payu_salt)
        parts.append(status)
        if with_split:
            parts.append(split or "")
        parts.extend(_RESERVED)
        parts.extend(udfs_reversed)
        parts.extend(tail)
        return parts

    candidates = [chain(with_split=False, with_extra=False)]
    if split is not None:
        candidates.append(chain(with_split=True, with_extra=False))
    if extra is not None:
        candidates.append(chain(with_split=False, with_extra=True))
    if split is not None and extra is not None:
        candidates.append(chain(with_split=True, with_extra=True))
    return candidates


def response_hash(fields: Mapping[str, str]) -> str:
    """The plain reverse chain. Exposed for tests and for logging a mismatch."""
    return _sha512(_response_candidates(fields)[0])


def verify_response(fields: Mapping[str, str]) -> bool:
    """Whether this form is genuinely PayU's word about a payment.

    Used by BOTH the checkout return POST and the server-to-server webhook,
    because PayU sends the same field shape to both — so there is one decision
    here and two thin routes over it, rather than two verifiers to keep in step.
    """
    if not settings.payu_salt:
        # ⚠️ FAIL CLOSED. See the module docstring: there is no second
        # cryptographic credential here, and what this attests to is whether a
        # restaurant has paid and may trade.
        log.error("payu_salt is unset; refusing every PayU response")
        return False

    given = (fields.get("hash") or "").strip().lower()
    if not given:
        log.warning("rejected PayU response: no hash field")
        return False

    for candidate in _response_candidates(fields):
        if hmac.compare_digest(_sha512(candidate), given):
            return True

    # The txnid is ours and safe to log; the hash is not a secret but is noise.
    log.warning(
        "rejected PayU response for txnid %r: no variant matched",
        fields.get("txnid", "?"),
    )
    return False


def checkout_params(
    *,
    txnid: str,
    amount_paise: int,
    productinfo: str,
    firstname: str,
    email: str,
    phone: str,
    surl: str,
    furl: str,
    details: str,
) -> dict[str, str]:
    """The complete signed field set for the browser to POST. No network call.

    ⚠️ THE RETURNED DICT IS EXACTLY WHAT MUST BE POSTED — every key, no extras,
    no reordering of values. The hash covers these values, so a page that adds a
    helpful field or rewrites one invalidates it, and PayU's refusal will not say
    which. `frontend/components/admin/onboarding/PayStep.tsx` renders one hidden
    input per entry and nothing else.
    """
    if not configured():
        raise NotConfigured("PAYU_KEY / PAYU_SALT are unset")

    fields = {
        "key": settings.payu_key,
        "txnid": txnid,
        # ⚠️ THE SAME STRING GOES INTO THE HASH AND THE FORM. Converted once.
        "amount": amount_field(amount_paise),
        "productinfo": productinfo[:100],
        "firstname": firstname[:60],
        "email": email[:50],
        "phone": phone[:50],
        "surl": surl,
        "furl": furl,
        "api_version": API_VERSION,
        # 1 registers a standing instruction rather than taking a one-off.
        "si": "1",
        "si_details": details,
    }
    fields["hash"] = request_hash(fields, details)
    return fields


# ------------------------------------------------------------ the SI commands


def command_hash(command: str, var1: str) -> str:
    """`sha512(key|command|var1|salt)` — every postservice call shares it."""
    if not configured():
        raise NotConfigured("PAYU_KEY / PAYU_SALT are unset")
    return _sha512([settings.payu_key, command, var1, settings.payu_salt])


async def post_service(command: str, var1: str) -> dict:
    """One postservice call, form-encoded, with its hash.

    ⚠️ `data=`, NOT `json=`. These endpoints are form-encoded, and a JSON body
    earns a refusal that reads like a credential problem.
    """
    if not configured():
        raise NotConfigured("PAYU_KEY / PAYU_SALT are unset")

    payload = {
        "key": settings.payu_key,
        "command": command,
        "var1": var1,
        "hash": command_hash(command, var1),
    }

    try:
        async with httpx.AsyncClient(timeout=20.0) as http:
            response = await http.post(POSTSERVICE[settings.payu_mode], data=payload)
    except httpx.HTTPError as exc:
        raise PayUError(f"could not reach PayU: {exc}") from exc

    if response.status_code >= 400:
        # PayU puts the reason in the body and it is addressed to whoever has to
        # fix it. Kept verbatim, for `subscription_charges.last_error`'s reason.
        detail = response.text[:300]
        log.error("PayU refused %s (%s): %s", command, response.status_code, detail)
        raise PayUError(detail)

    try:
        body = response.json()
    except ValueError:
        # ⚠️ PayU DOES NOT ALWAYS ANSWER JSON ON A REFUSAL, and an unhandled
        # decode error here would surface as a crashed reconciler tick rather
        # than as a failed charge with a readable reason.
        detail = response.text[:300]
        log.error("PayU answered %s with non-JSON: %s", command, detail)
        raise PayUError(detail or "PayU returned an empty body")

    return body if isinstance(body, dict) else {"status": 0, "msg": str(body)[:300]}


async def pre_debit(
    *,
    authpayuid: str,
    request_id: str,
    debit_on: date,
    amount_paise: int,
    invoice_display_number: str | None = None,
    mandate_seq_no: int | None = None,
) -> dict:
    """The notification that makes a later debit legal.

    ⚠️ MANDATORY, AND THE DEBIT FAILS WITHOUT IT. At least 48 hours before the
    debit for cards and for standard-frequency UPI, and at most 30 days ahead.
    `app/billing/schedule.py` owns those bounds; this function only sends.

    `invoiceDisplayNumber` is required for cards and ignored for UPI;
    `mandateSeqNo` is the reverse. Both are passed only when present, because
    sending a field PayU does not expect for the instrument is its own refusal.
    """
    var1: dict[str, object] = {
        "authpayuid": authpayuid,
        "requestId": request_id,
        "debitDate": debit_on.isoformat(),
        "amount": amount_field(amount_paise),
    }
    if invoice_display_number:
        var1["invoiceDisplayNumber"] = invoice_display_number
    if mandate_seq_no is not None:
        var1["mandateSeqNo"] = mandate_seq_no
    return await post_service("pre_debit_SI", json.dumps(var1, separators=(",", ":")))


async def si_transaction(
    *,
    authpayuid: str,
    txnid: str,
    amount_paise: int,
    invoice_display_number: str | None = None,
    mandate_seq_no: int | None = None,
    phone: str | None = None,
    email: str | None = None,
) -> dict:
    """The debit itself.

    ⚠️ `invoiceDisplayNumber` MUST BE THE SAME VALUE SENT TO `pre_debit`, which
    is why it is stored on the charge row rather than regenerated here.
    """
    var1: dict[str, object] = {
        "authpayuid": authpayuid,
        "amount": amount_field(amount_paise),
        "txnid": txnid,
    }
    if invoice_display_number:
        var1["invoiceDisplayNumber"] = invoice_display_number
    if mandate_seq_no is not None:
        var1["mandateSeqNo"] = mandate_seq_no
    if phone:
        var1["phone"] = phone
    if email:
        var1["email"] = email
    return await post_service("si_transaction", json.dumps(var1, separators=(",", ":")))


async def verify_payment(txnid: str) -> dict:
    """What PayU says happened to one of our transactions.

    ⚠️ THE LEG THAT MAKES THE WEBHOOK OPTIONAL RATHER THAN LOAD-BEARING. A
    browser that never came back and a webhook that was never configured leave
    the same evidence — a `txnid` with no verdict — and this answers it. It is
    also how a mandate approved in the owner's UPI app minutes after they closed
    the tab still becomes an active subscription.
    """
    return await post_service("verify_payment", txnid)


#: What PayU puts in `status` when it has no record of a transaction.
#:
#: ⚠️ IT REPORTS ABSENCE AS A VALUE, NOT AS AN ABSENT KEY, AND THAT COST A BUG.
#: A `verify_payment` for a txnid PayU has never seen returns the key present
#: with `{"mihpayid": "Not Found", "status": "Not Found"}` — so a reader that
#: only checked whether the key existed got a truthy dict back and concluded a
#: transaction existed. Confirmed against `test.payu.in` on 2026-09-13; the
#: exact reply is pinned in `tests/billing/test_payu_hash.py`.
NOT_FOUND = "not found"


def read_transaction(body: dict, txnid: str) -> dict | None:
    """One transaction out of a `verify_payment` reply, or None.

    PayU nests the answer under `transaction_details`, keyed by our txnid.
    Returns None when PayU has no record of it — which is a normal answer for a
    checkout the owner abandoned, and is the ONLY case in which "PayU does not
    know about it" is reliable evidence that no money moved.

    ⚠️ ABSENCE IS TWO DIFFERENT SHAPES AND BOTH MEAN THE SAME THING: the key
    missing, and the key present carrying `status: "Not Found"`. PayU uses the
    second. Treating it as a real transaction feeds `"Not Found"` to `verdict`,
    which reads anything unrecognised as `pending` — so a charge PayU never
    received would sit pending forever, re-queried on every tick and never
    retried, and that cycle would never be collected.
    """
    details = body.get("transaction_details")
    if not isinstance(details, dict):
        return None
    row = details.get(txnid)
    if not isinstance(row, dict):
        return None
    if str(row.get("status", "")).strip().lower() == NOT_FOUND:
        return None
    return row

