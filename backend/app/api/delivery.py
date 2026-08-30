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

from fastapi import APIRouter, BackgroundTasks, Header, HTTPException, Request, status
from fastapi.responses import PlainTextResponse
from sqlalchemy import select

from app.core.config import settings
from app.core.db import SessionLocal
from app.delivery.status import apply_status
from app.delivery.shadowfax import STATUS_MAP as SFX_STATUS_MAP
from app.delivery.shadowfax import _booking as _sfx_booking
from app.delivery.uber import STATUS_MAP, _booking
from app.models.delivery import CourierProvider, Delivery, DeliveryStatus

log = logging.getLogger("nokvo.api.delivery")

router = APIRouter(prefix="/api/webhooks/delivery", tags=["webhooks"])


@router.post("/{provider}/{path_token}")
async def courier_callback(
    provider: str,
    path_token: str,
    request: Request,
    background: BackgroundTasks,
    x_postmates_signature: str | None = Header(default=None),
) -> PlainTextResponse:
    """A courier's status update. Acked immediately, applied in the background."""
    if not settings.delivery_callback_token:
        log.error("delivery_callback_token is unset; refusing courier webhook")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "courier webhook is not configured"
        )
    if not secrets.compare_digest(path_token, settings.delivery_callback_token):
        log.warning("rejected courier webhook: bad path token")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "bad token")

    try:
        known = CourierProvider(provider)
    except ValueError:
        log.warning("rejected courier webhook: unknown provider %r", provider)
        raise HTTPException(status.HTTP_404_NOT_FOUND, "unknown provider") from None

    raw = await request.body()
    if known is CourierProvider.uber_direct and not _signed(raw, x_postmates_signature):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "bad signature")

    background.add_task(handle_callback, known, _parse(raw))
    return PlainTextResponse("EVENT_RECEIVED")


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


async def handle_callback(provider: CourierProvider, payload: dict) -> None:
    """Apply one courier update, in its own session and its own transaction."""
    external_id, new_status, booking = _read(provider, payload)
    if not external_id or new_status is None:
        return

    async with SessionLocal() as db:
        delivery = (
            await db.execute(
                select(Delivery).where(
                    Delivery.provider == provider,
                    Delivery.external_id == external_id,
                )
            )
        ).scalars().first()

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
