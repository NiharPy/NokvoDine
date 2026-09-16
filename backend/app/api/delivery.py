"""Courier status callbacks, and the one thing they are allowed to change.

ONE URL FOR THE WHOLE PLATFORM, which is what makes this different from the
WhatsApp webhook next door. Uber registers a single callback per app and knows
nothing about our tenants, so the payload's own `delivery_id` is the only way
back to a restaurant — resolved against `deliveries.external_id`, a value we
wrote ourselves when we booked. A courier cannot name a tenant it was never
told about, which is exactly the property that keeps this route from being a
way to reach another restaurant's orders.

AUTHENTICATION, IN THE GUPSHUP SHAPE
  * A high-entropy token in the path, compared in constant time. Unset refuses
    every request — an empty secret is never "checking is off".
  * Uber's `X-Postmates-Signature`, an HMAC-SHA256 of the raw body, verified
    WHEN A SECRET IS CONFIGURED and in addition to the token, never instead.

ACK FIRST, PROCESS AFTER. Uber retries anything that is not a fast 200, so a
handler that books, writes and messages inline earns duplicate deliveries. The
work runs in a background task with its OWN session — FastAPI finalises `yield`
dependencies before background tasks run, so reusing the request's session here
is a use-after-close.

⚠️ A REDELIVERED CALLBACK MUST NOT ADVANCE ANYTHING TWICE, and the retries are
not hypothetical: they are the normal consequence of the ack-first design.
`app/delivery/status.py` makes that structural rather than checked — a status
no further along than the one on the row changes nothing.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import secrets

from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    Header,
    HTTPException,
    Request,
    status,
)
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import SessionLocal, get_session
from app.delivery.status import apply_status
from app.delivery.pidge import STATUS_MAP as PIDGE_STATUS_MAP
from app.delivery.pidge import _booking as _pidge_booking
from app.delivery.shadowfax import STATUS_MAP as SFX_STATUS_MAP
from app.delivery.shadowfax import _booking as _sfx_booking
from app.delivery.uber import STATUS_MAP, _booking
from app.models.delivery import (
    CourierAccount,
    CourierProvider,
    Delivery,
    DeliveryStatus,
)

log = logging.getLogger("nokvo.api.delivery")

router = APIRouter(prefix="/api/webhooks/delivery", tags=["webhooks"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


#: Header names a provider might put a webhook secret in. ⚠️ **THE LIST COSTS
#: NOTHING SECURITY-WISE AND SAVES A ROUND TRIP WITH SUPPORT.** Authentication
#: is by VALUE — the token has to equal a secret we minted — so widening where
#: we look for it cannot let anybody in; it only decides whether a correctly
#: configured provider is understood or 404s in silence.
#:
#: Pidge's dashboard has a "Webhook URL" field and a separate "Auth Token"
#: field, and does not say which header carries the second. Rather than ask and
#: wait, every plausible one is read and `_authenticated` logs WHICH ONE
#: arrived — the same instrument-instead-of-guess move `_read_pidge` and
#: `pidge._note_position_contract` make.
_TOKEN_HEADERS: tuple[str, ...] = (
    "authorization",
    "x-auth-token",
    "auth-token",
    "x-webhook-token",
    "x-webhook-auth",
    "x-pidge-token",
    "x-api-key",
    "token",
)


def _offered_tokens(request: Request, path_token: str) -> list[tuple[str, str]]:
    """Every (source, token) this request could be authenticating with.

    ⚠️ A SECRET IN A URL IS THE WEAKER PLACE FOR IT, which is why the header
    form is supported rather than merely tolerated: path segments reach access
    logs, proxy logs and error reports, and a token in one cannot be redacted
    after the fact. The path form stays because Uber and Shadowfax are already
    registered that way and a working integration is not worth breaking.

    `Bearer ` is stripped when present. Pidge's own API returns a login token
    that ALREADY carries that prefix — see `pidge.py`'s first trap — so a
    provider echoing one back is entirely plausible.
    """
    offered: list[tuple[str, str]] = []
    if path_token:
        offered.append(("path", path_token))
    for name in _TOKEN_HEADERS:
        raw = (request.headers.get(name) or "").strip()
        if not raw:
            continue
        if raw.lower().startswith("bearer "):
            raw = raw[len("bearer ") :].strip()
        if raw:
            offered.append((name, raw))
    return offered


@router.post("/{provider}")
@router.post("/{provider}/")
async def courier_callback_tokenless(
    provider: str,
    request: Request,
    background: BackgroundTasks,
    db: SessionDep,
    x_postmates_signature: str | None = Header(default=None),
) -> PlainTextResponse:
    """The same callback, with the secret in a header instead of the URL.

    ⚠️ **THIS EXISTS BECAUSE A PROVIDER'S FORM DECIDES THE SHAPE, NOT US.**
    Pidge asks for a URL and an auth token as two fields, so a URL with a token
    glued on the end is not what an operator will type into it — they will paste
    the clean URL, and every callback will 404 against a route that only matches
    with a token segment. Measured: `POST /api/webhooks/delivery/pidge/`
    returned 404 in production while the integration looked configured on their
    side.
    """
    return await courier_callback(
        provider, "", request, background, db, x_postmates_signature
    )


@router.post("/{provider}/{path_token}")
async def courier_callback(
    provider: str,
    path_token: str,
    request: Request,
    background: BackgroundTasks,
    db: SessionDep,
    x_postmates_signature: str | None = Header(default=None),
) -> PlainTextResponse:
    """A courier's status update. Acked immediately, applied in the background.

    ⚠️ **TWO KINDS OF TOKEN REACH THIS PATH, AND THEY MEAN DIFFERENT THINGS.**
    The platform token is one secret for the whole deployment — the right shape
    for Uber, which registers a single callback per app and is our account, not
    a restaurant's. An ACCOUNT token names one `courier_accounts` row, which is
    what a provider each restaurant holds its own account with needs: the URL
    goes into THEIR Pidge account, so the secret in it must not be able to touch
    anybody else's deliveries.

    ⚠️ AN ACCOUNT TOKEN ALSO CARRIES A TENANT, AND THE HANDLER NEEDS ONE. See
    `handle_callback`: resolving a delivery by the provider's id alone is only
    sound while those ids come from a single account.
    """
    if not settings.delivery_callback_token:
        # The deployment-level switch, unchanged: an empty secret is never
        # "checking is off". Per-account tokens are an addition to a configured
        # deployment, not a way to run without one.
        log.error("delivery_callback_token is unset; refusing courier webhook")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "courier webhook is not configured"
        )

    try:
        known = CourierProvider(provider)
    except ValueError:
        log.warning("rejected courier webhook: unknown provider %r", provider)
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown provider") from None

    restaurant_id = await _authenticated(db, known, request, path_token)

    raw = await request.body()
    if known is CourierProvider.uber_direct and not _signed(raw, x_postmates_signature):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "bad signature")

    background.add_task(handle_callback, known, _parse(raw), restaurant_id)
    return PlainTextResponse("EVENT_RECEIVED")


async def _authenticated(
    db: AsyncSession,
    provider: CourierProvider,
    request: Request,
    path_token: str,
) -> int | None:
    """The restaurant this callback speaks for, or a 403. `None` is platform.

    Tries every token the request offers, in the URL and then in the headers,
    and stops at the first that matches something we minted. The platform token
    names no tenant — Uber's shape, one account that is ours. An account token
    names one restaurant, which is what `handle_callback` scopes its lookup by.

    ⚠️ AND IT LOGS THE HEADER NAME, NEVER THE TOKEN. Which field a provider puts
    its secret in is undocumented for Pidge, so the first successful callback is
    what makes it known; the secret itself has no business in a log line.
    """
    offered = _offered_tokens(request, path_token)

    for source, token in offered:
        if secrets.compare_digest(token, settings.delivery_callback_token):
            if source != "path":
                log.info("courier webhook authenticated by %s header", source)
            return None

        account = await _account_for_token(db, provider, token)
        if account is not None:
            if source != "path":
                log.info(
                    "%s account %s authenticated by %s header",
                    provider.value, account.restaurant_id, source,
                )
            return account.restaurant_id

    # ⚠️ THE SOURCES, NOT THE VALUES. "which fields did it try" is the whole
    # diagnostic when a provider's form has been filled in and nothing arrives;
    # printing what it tried with would put a live secret in the log of a
    # request that failed BECAUSE the secret was wrong.
    log.warning(
        "rejected %s webhook: no usable token (offered: %s)",
        provider.value,
        ", ".join(name for name, _ in offered) or "nothing",
    )
    raise HTTPException(status.HTTP_403_FORBIDDEN, "bad token")


async def _account_for_token(
    db: AsyncSession, provider: CourierProvider, path_token: str
) -> CourierAccount | None:
    """The courier account this token belongs to, if any.

    ⚠️ NULL IS NOT A TOKEN. Every account connected before callback tokens
    existed carries `NULL`, and an empty path segment cannot route here — but
    the guard is written rather than relied upon, because a query for
    `callback_token = ''` matching a row someone stored an empty string on
    would authenticate every account at once.

    ⚠️ AND THE STORED VALUE IS COMPARED IN CONSTANT TIME EVEN THOUGH THE INDEX
    ALREADY FOUND IT. The rule in this file is that secrets are compared with
    `compare_digest`; an equality lookup that returns a row has already told us
    the answer, so this is belt-and-braces rather than the whole check — but the
    rule is cheaper to keep than to reason about each time.
    """
    if not path_token:
        return None

    account = (
        await db.execute(
            select(CourierAccount).where(
                CourierAccount.provider == provider,
                CourierAccount.callback_token == path_token,
            )
        )
    ).scalars().first()

    if account is None or not account.callback_token:
        return None
    if not secrets.compare_digest(account.callback_token, path_token):  # pragma: no cover
        return None
    return account


def _signed(raw: bytes, header: str | None) -> bool:
    """Uber's body signature, checked only when a secret is configured.

    Unset means the path token is the whole check — the Gupshup position, and
    stated here rather than left to be inferred. A secret that IS set and does
    not match fails closed, the lesson `webhooks.py` records about a signature
    check that used to return True whenever the secret was empty.
    """
    if not settings.uber_webhook_secret:
        return True
    if not header:
        log.warning("rejected uber webhook: signature header missing")
        return False
    expected = hmac.new(
        settings.uber_webhook_secret.encode(), raw, hashlib.sha256
    ).hexdigest()
    if not hmac.compare_digest(expected, header.strip()):
        log.warning("rejected uber webhook: signature mismatch")
        return False
    return True


def _parse(raw: bytes) -> dict:
    """Never raise on a malformed body — the ack has to go out regardless."""
    try:
        parsed = json.loads(raw.decode("utf-8") or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        log.warning("malformed courier webhook payload: %s", exc)
        return {}
    return parsed if isinstance(parsed, dict) else {}


async def handle_callback(
    provider: CourierProvider, payload: dict, restaurant_id: int | None = None
) -> None:
    """Apply one courier update, in its own session and its own transaction.

    ⚠️ **`restaurant_id` IS FROM THE URL'S TOKEN, NEVER FROM THE PAYLOAD.** It
    is present when the callback arrived on an account's own URL, and it scopes
    the lookup to that restaurant. A courier still cannot name a tenant — it
    names its own delivery id, and the token names the account; nothing a
    provider puts in the body selects a restaurant.
    """
    external_id, new_status, booking = _read(provider, payload)
    if not external_id or new_status is None:
        return

    async with SessionLocal() as db:
        where = [
            Delivery.provider == provider,
            Delivery.external_id == external_id,
        ]
        if restaurant_id is not None:
            where.append(Delivery.restaurant_id == restaurant_id)

        rows = (await db.execute(select(Delivery).where(*where))).scalars().all()

        # ⚠️ **AMBIGUITY IS REFUSED, NOT RESOLVED BY TAKING THE FIRST ROW.** This
        # used to be `.first()`, which is correct exactly while a provider's
        # external ids are globally unique — true of Uber, where the account is
        # ours and there is one of it. A provider each restaurant holds its own
        # account with need only make ids unique WITHIN an account, so two
        # restaurants can hold the same one, and picking either would write a
        # status, a rider's name and a tracking URL onto another restaurant's
        # order. Dropping the update is recoverable; the poll still runs. A
        # cross-tenant write is not.
        if len(rows) > 1:
            log.error(
                "refusing an ambiguous %s callback: %s deliveries share "
                "external_id %r%s. Register this account's own callback URL so "
                "the update names a restaurant.",
                provider.value,
                len(rows),
                external_id,
                "" if restaurant_id is None else f" for restaurant {restaurant_id}",
            )
            return

        delivery = rows[0] if rows else None

        if delivery is None:
            # Not ours, or ours from before a database reset. Logged and
            # dropped: raising would earn a retry for something no retry fixes.
            log.info(
                "courier webhook for unknown %s delivery %s",
                provider.value, external_id,
            )
            return

        if await apply_status(db, delivery, new_status, booking=booking):
            await db.commit()


def _read(
    provider: CourierProvider, payload: dict
) -> tuple[str | None, DeliveryStatus | None, object]:
    """One provider's callback into (their id, our status, their detail).

    Provider-specific by design, and the only provider-specific thing in this
    module — everything below `apply_status` is the same for every courier,
    which is the seam `app/delivery/base.py` exists to create.
    """
    if provider is CourierProvider.shadowfax:
        return _read_shadowfax(payload)

    if provider is CourierProvider.pidge:
        return _read_pidge(payload)

    if provider is not CourierProvider.uber_direct:
        return None, None, None

    if payload.get("kind") not in (None, "event.delivery_status"):
        # `event.courier_update` carries a live driver location. Rendering it is
        # a frontend project; it is not a status change and must not be read as
        # one.
        return None, None, None

    body = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    external_id = str(
        payload.get("delivery_id") or body.get("id") or payload.get("id") or ""
    )
    raw_status = str(payload.get("status") or body.get("status") or "")
    mapped = STATUS_MAP.get(raw_status)
    if not external_id or mapped is None:
        log.info("uber callback ignored: id=%r status=%r", external_id, raw_status)
        return None, None, None

    return external_id, DeliveryStatus(mapped), _booking("uber_direct", body or payload)


def _read_pidge(payload: dict) -> tuple[str | None, DeliveryStatus | None, object]:
    """Pidge's push callback, applied through the shape we DID measure.

    ⚠️ **PIDGE NEVER SENT US ONE, AND THIS IS WRITTEN SO THAT THE FIRST ONE
    MEASURES ITSELF.** `app/delivery/pidge.py`'s header is a list of what
    guessing that provider cost — *"EVERY CONTRACT BELOW WAS MEASURED, NOT
    REMEMBERED"* — so nothing here invents an envelope. It reads the ORDER
    OBJECT, which was measured, in both the shapes a callback could plausibly
    carry it: wrapped in `data` exactly as `GET /order/{id}` returns it, or
    posted bare. Anything else is refused and its SHAPE logged, which is the
    only way this contract becomes known without a document.

    ⚠️ AND UNTIL THEN, EVERY PIDGE CALLBACK WAS DROPPED IN SILENCE. `_read`
    returned `None, None, None` for this provider with no log line at all — the
    same failure the credential refusal had, where "two greps across the API
    logs, 30 minutes and 2 hours, both empty" was the cost of a handler that
    told nobody. A payload we cannot read is now a line that says what arrived.

    ⚠️ THE STATUS IS MAPPED EXPLICITLY RATHER THAN THROUGH `_booking`, which
    defaults an unknown one to `booked`. That default is right for a poll —
    `track()` is asking about an order it knows exists — and wrong for a push,
    where an unrecognised event is not a status change and must be ignored the
    way Uber's and Shadowfax's are. The details still come from `_booking`, so
    there is one reading of a Pidge order in this codebase and not two.

    ⚠️ `source_order_id` IS NOT A KEY TO MATCH ON. It is the reference WE sent —
    our own order code — and `deliveries.external_id` holds PIDGE's id, which
    is what `book()` stored and `track()` polls. Exactly the trap
    `_read_shadowfax` documents about `order_id`, and it would resolve the wrong
    column while looking like it worked.

    ⚠️ NO SIGNATURE. Whether Pidge signs a callback is unknown, so the
    high-entropy path token is the whole check — the Shadowfax position, stated
    rather than left as an apparent omission. If they do sign, that check is
    added beside `_signed` and not instead of the token.
    """
    body = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(body, dict):
        log.info("pidge callback ignored: body is %s", type(body).__name__)
        return None, None, None

    trips = body.get("trips") if isinstance(body.get("trips"), list) else []
    trip = trips[0] if trips and isinstance(trips[0], dict) else {}

    external_id = str(body.get("id") or trip.get("id") or "")
    raw_status = str(trip.get("status") or body.get("status") or "").lower()
    mapped = PIDGE_STATUS_MAP.get(raw_status)

    # ⚠️ TWO REFUSALS, AND THE LOG MUST TELL THEM APART. No id at all means the
    # contract is not the one this reads — go fix the parser. An id with an
    # event we do not map is a hub scan that means nothing to a diner, which is
    # routine. One line for both would drown the first in the second.
    #
    # ⚠️ AND THE SHAPE, NEVER THE VALUES: this payload carries a diner's address
    # and a rider's mobile. The key names identify the contract; the contents
    # must not reach a log.
    if not external_id:
        log.info(
            "pidge callback not understood — no order id in it: status=%r shape=%s",
            raw_status, _shape(payload),
        )
        return None, None, None

    if mapped is None:
        # ⚠️ THE SHAPE IS ON THIS LINE TOO, AND IT IS MEANT TO COME OFF. Until
        # Pidge's contract is confirmed we cannot tell an event we correctly
        # ignore from a payload whose id we matched by luck, so the routine line
        # carries the evidence as well. Drop it once a real callback has been
        # read.
        log.info(
            "pidge callback ignored: id=%r event=%r shape=%s",
            external_id, raw_status, _shape(payload),
        )
        return None, None, None

    wrapped = payload if isinstance(payload.get("data"), dict) else {"data": body}
    return (
        external_id,
        DeliveryStatus(mapped),
        # `fallback_fee=0` because a callback is not a price: `_refresh` skips a
        # falsy fee, so a push that omits one cannot blank what booking charged.
        _pidge_booking(wrapped, fallback_fee=0, reference=external_id),
    )


def _shape(value: object, *, depth: int = 5) -> object:
    """A payload's KEYS and value TYPES, for a log line. Never its contents.

    What identifies an unknown contract is the field names and where they nest;
    what must never reach a log is an address, a phone number or a name. So a
    dict becomes its keys, a list becomes its first element's shape, and every
    leaf becomes the name of its type.

    ⚠️ THE DEPTH IS NOT ARBITRARY. Pidge's own order object nests the
    interesting part four levels down — `data.trips[].rider.name` — so a
    shallower walk would print `{'data': {'trips': ['…']}}` and answer none of
    the question this log line exists to answer.
    """
    if depth <= 0:
        return "…"
    if isinstance(value, dict):
        return {
            str(key): _shape(item, depth=depth - 1)
            for key, item in list(value.items())[:40]
        }
    if isinstance(value, list):
        return [_shape(value[0], depth=depth - 1), "…"] if value else []
    return type(value).__name__


def _read_shadowfax(
    payload: dict,
) -> tuple[str | None, DeliveryStatus | None, object]:
    """Shadowfax's push callback, which is flat and has no envelope.

        {"awb_number": "SF1234567890ABC", "event": "cancelled_by_customer",
         "comments": "Cancelled By Customer", "order_id": "ABC1234567890",
         "event_timestamp": "2020-01-01 10:10:10", "client_id": "01"}

    ⚠️ `awb_number` IS THE KEY, NOT `order_id`. `order_id` is the value WE sent
    as `client_order_id` — our own order code — and matching on it would look
    like it worked while resolving the wrong column: `deliveries.external_id`
    holds the AWB, which is what `book()` stored and what `track()` polls.

    ⚠️ NO SIGNATURE TO CHECK. Shadowfax's own documentation marks the callback's
    authentication key "Non-mandatory", so unlike Uber there is no HMAC here and
    the high-entropy path token is the whole check — the Gupshup position, and
    stated rather than left as an apparent omission beside `_signed`.

    ⚠️ `comments` IS NOT READ. It carries free text from the rider's app, which
    is exactly the sort of thing that ends up rendered somewhere; the status is
    the only field this route is allowed to act on.
    """
    external_id = str(payload.get("awb_number") or "")
    raw_status = str(payload.get("event") or "").lower()
    mapped = SFX_STATUS_MAP.get(raw_status)
    if not external_id or mapped is None:
        # Shadowfax's e-commerce vocabulary has many states a food delivery
        # never reaches. An unmapped one is not an error — it is a hub scan that
        # means nothing to a diner.
        log.info(
            "shadowfax callback ignored: awb=%r event=%r", external_id, raw_status
        )
        return None, None, None

    return (
        external_id,
        DeliveryStatus(mapped),
        _sfx_booking(
            {"order_details": {"awb_number": external_id, "status": raw_status}},
            fallback_fee=0,
            reference=external_id,
        ),
    )
