"""The delivery wallet over HTTP: reading it, topping it up, and the webhook.

THREE SURFACES, AND THEY HAVE THREE DIFFERENT CALLERS.

    /api/wallet/*            the restaurant, on its own wallet, tenant-scoped
    /api/admin/.../wallet    staff, on any wallet — opening it and adjusting it
    /api/webhooks/wallet/*   Razorpay, authenticated by a signature and nothing else

⚠️ THE WEBHOOK IS THE ONLY THING THAT CREDITS. Razorpay's checkout hands the
browser a payment id and a signature, and the browser then POSTs them wherever
we told it to. A page can send whatever it likes. So there is deliberately no
"confirm my payment" endpoint here — the console polls its own balance and the
money appears when Razorpay says so, over a channel a page cannot forge.

⚠️ ACK FAST, PROCESS AFTER, as `app/api/delivery.py` does. Razorpay retries
anything slower than a quick 2xx, so a handler that credits, writes and
messages inline earns duplicate webhooks — and duplicates here are real money,
which is why the `payment_id` unique constraint is the actual defence rather
than a nicety.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Header, HTTPException, Request, status
from fastapi.responses import PlainTextResponse
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.core.db import get_session
from app.core.tenancy import RestaurantId
from app.models.wallet import (
    DeliveryWallet,
    TopupStatus,
    WalletEntry,
    WalletTopup,
)
from app.schemas.wallet import TopupIn, TopupOut, WalletEntryOut, WalletOut
from app.wallet import razorpay
from app.wallet import service

log = logging.getLogger("nokvo.api.wallet")

router = APIRouter(prefix="/api/wallet", tags=["wallet"])
hooks = APIRouter(prefix="/api/webhooks/wallet", tags=["webhooks"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]

#: How much of the ledger the console shows. Enough to answer "where did it
#: go" without paging, and the full history is a staff question.
RECENT = 20


async def _view(db: AsyncSession, wallet: DeliveryWallet) -> WalletOut:
    entries = (
        await db.execute(
            select(WalletEntry)
            .where(WalletEntry.wallet_id == wallet.id)
            .order_by(WalletEntry.id.desc())
            .limit(RECENT)
        )
    ).scalars().all()

    return WalletOut(
        balance_paise=wallet.balance_paise,
        low=wallet.low(),
        low_balance_warned_at=wallet.low_balance_warned_at,
        entries=[WalletEntryOut.model_validate(e) for e in entries],
    )


@router.get("", response_model=WalletOut | None)
async def read_wallet(db: SessionDep, rid: RestaurantId) -> WalletOut | None:
    """This restaurant's wallet, or null.

    ⚠️ NULL IS A REAL ANSWER AND THE CONSOLE HAS TO RENDER IT. A restaurant
    that was never put on the prepaid model has no wallet, and showing it a
    balance of ₹0 would say it had run out of something it never had.
    """
    wallet = await service.wallet_for(db, rid)
    return None if wallet is None else await _view(db, wallet)


@router.post("/topup", response_model=TopupOut)
async def start_topup(
    body: TopupIn, db: SessionDep, rid: RestaurantId
) -> TopupOut:
    """Open a Razorpay order for this restaurant to pay against.

    ⚠️ THIS CREDITS NOTHING. It records an intent and returns an order id. The
    money arrives — or does not — over the webhook, which is the only thing
    that can prove it.
    """
    wallet = await service.wallet_for(db, rid)
    if wallet is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "This restaurant is not on prepaid delivery. Ask NOKVO to set up a "
            "delivery wallet first.",
        )

    try:
        order_id = await razorpay.create_order(
            body.amount_paise,
            receipt=f"wallet-{rid}",
            restaurant_id=rid,
        )
    except razorpay.NotConfigured as exc:
        # A deployment problem, not the restaurant's. 503, and the detail says
        # what a human has to fix — the same posture `app/api/delivery.py`
        # takes for an unset callback token.
        log.error("cannot start a top-up: %s", exc)
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Top-ups are not configured on this deployment yet.",
        ) from exc
    except razorpay.RazorpayError as exc:
        raise HTTPException(status.HTTP_502_BAD_GATEWAY, str(exc)) from exc

    db.add(
        WalletTopup(
            restaurant_id=rid,
            razorpay_order_id=order_id,
            amount_paise=body.amount_paise,
            status=TopupStatus.pending,
        )
    )
    await db.commit()

    return TopupOut(
        razorpay_order_id=order_id,
        razorpay_key_id=settings.razorpay_key_id,
        amount_paise=body.amount_paise,
    )


# ------------------------------------------------------------------ the webhook


@hooks.post("/{path_token}")
async def razorpay_webhook(
    path_token: str,
    request: Request,
    x_razorpay_signature: Annotated[str | None, Header()] = None,
    db: AsyncSession = Depends(get_session),
) -> PlainTextResponse:
    """Razorpay telling us money moved.

    TWO CHECKS, AND BOTH ARE REQUIRED. A high-entropy token in the path — the
    Gupshup shape `app/api/delivery.py` uses — and the body signature. Unlike
    the courier callback, the signature here is NOT optional: that route has a
    path token as a second credential and does not move money, and this one
    credits a wallet.
    """
    if not settings.delivery_callback_token:
        log.error("delivery_callback_token is unset; refusing wallet webhook")
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "webhook is not configured"
        )

    import secrets as _secrets

    if not _secrets.compare_digest(path_token, settings.delivery_callback_token):
        log.warning("rejected wallet webhook: bad path token")
        raise HTTPException(status.HTTP_403_FORBIDDEN, "bad token")

    raw = await request.body()
    if not razorpay.verify(raw, x_razorpay_signature):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "bad signature")

    import json

    try:
        payload = json.loads(raw.decode("utf-8") or "{}")
    except (json.JSONDecodeError, UnicodeDecodeError) as exc:
        # Never raise on a malformed body: the ack has to go out regardless, or
        # Razorpay retries something that will never parse.
        log.warning("malformed razorpay payload: %s", exc)
        return PlainTextResponse("OK")

    captured = razorpay.read_capture(payload if isinstance(payload, dict) else {})
    if captured is None:
        # Every other event Razorpay sends to this endpoint. Acked, not acted
        # on — see `read_capture`.
        return PlainTextResponse("OK")

    await apply_capture(db, captured)
    return PlainTextResponse("OK")


async def apply_capture(db: AsyncSession, captured: razorpay.Captured) -> bool:
    """Credit one verified payment. Idempotent. Returns whether it moved money.

    ⚠️ IDEMPOTENT BY THE DATABASE, NOT BY THIS CHECK. The lookup below turns a
    redelivery into a quiet no-op, which is the common case; the unique
    constraint on `delivery_wallet_entries.payment_id` is what holds when two
    redeliveries arrive at once and both pass the lookup before either commits.
    An application-level check alone would lose that race, and losing it means
    crediting twice.

    ⚠️ THE AMOUNT COMES FROM RAZORPAY, NOT FROM OUR INTENT ROW. If somebody
    paid a different amount than we asked for, the wallet gets what was
    actually paid — inventing the difference in either direction would be
    worse than recording what happened.
    """
    already = (
        await db.execute(
            select(WalletEntry).where(WalletEntry.payment_id == captured.payment_id)
        )
    ).scalars().first()
    if already is not None:
        log.info("razorpay payment %s already credited", captured.payment_id)
        return False

    topup = (
        await db.execute(
            select(WalletTopup).where(
                WalletTopup.razorpay_order_id == captured.order_id
            )
        )
    ).scalars().first()
    if topup is None:
        # A payment for an order we never created. Not ours to credit — and
        # loud, because the only ways here are a shared webhook endpoint or
        # somebody else's integration pointed at us.
        log.error(
            "razorpay payment %s is for unknown order %s; not credited",
            captured.payment_id, captured.order_id,
        )
        return False

    wallet = await service.wallet_for(db, topup.restaurant_id)
    if wallet is None:
        log.error(
            "razorpay payment %s is for restaurant %s, which has no wallet",
            captured.payment_id, topup.restaurant_id,
        )
        return False

    await service.credit(
        db,
        wallet,
        captured.amount_paise,
        payment_id=captured.payment_id,
        note=f"Razorpay {captured.order_id}",
    )
    topup.status = TopupStatus.paid
    topup.payment_id = captured.payment_id
    await db.commit()

    log.info(
        "wallet topped up: restaurant %s, %s paise, payment %s",
        topup.restaurant_id, captured.amount_paise, captured.payment_id,
    )
    return True
