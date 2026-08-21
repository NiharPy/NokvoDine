"""`/api/whatsapp/*` — the console's view of its own WhatsApp connection.

Tenant-scoped through `app/core/tenancy.py`, never through a body or query
parameter. A restaurant id in a request body would let any signed-in merchant
connect, poll, or retire another restaurant's WhatsApp number, which is the
same cross-tenant failure `RestaurantId` exists to prevent everywhere else.

NOTHING HERE RETURNS A CREDENTIAL. `ConnectionOut` is built field by field
rather than from the ORM row, so a token can never be added to the model later
and serialised to a browser by accident.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import CurrentUser
from app.core.db import get_session
from app.core.tenancy import RestaurantId
from app.models.restaurant import Restaurant
from app.models.catalog import CatalogProduct, ProductState
from app.models.menu import MenuItem
from app.models.whatsapp import WhatsAppAccount
from app.onboarding.provider import OnboardingError
from app.onboarding.service import OnboardingService

log = logging.getLogger("nokvo.api.whatsapp")

router = APIRouter(prefix="/api/whatsapp", tags=["whatsapp"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


class ConnectionOut(BaseModel):
    connected: bool
    status: str
    provider: str
    onboarding_method: str

    # Meta identity, for the console to display. `waba_id` and
    # `phone_number_id` are identifiers, not secrets — they appear in every
    # webhook payload — but the access token they authorise never leaves the
    # server.
    waba_id: str | None = None
    phone_number_id: str | None = None
    display_phone_number: str | None = None
    verified_name: str | None = None

    quality_rating: str | None = None
    messaging_limit: str | None = None

    signup_url: str | None = None
    subscription_verified: bool = False
    portable: bool = False
    last_error: str | None = None

    went_live_at: str | None = None


def _out(account: WhatsAppAccount | None) -> ConnectionOut:
    if account is None:
        return ConnectionOut(
            connected=False,
            status="not_connected",
            provider="",
            onboarding_method="",
        )
    return ConnectionOut(
        connected=account.is_active,
        status=account.status.value,
        provider=account.provider.value,
        onboarding_method=account.onboarding_method.value,
        waba_id=account.waba_id,
        phone_number_id=account.phone_number_id,
        display_phone_number=account.display_phone_number,
        verified_name=account.verified_name,
        quality_rating=account.quality_rating,
        messaging_limit=account.messaging_limit,
        # Only offered while it is still usable. A dead link presented as a
        # working one is worse than none: the restaurant clicks it, lands on an
        # error, and concludes the product is broken.
        signup_url=(
            account.embed_link
            if account.embed_link and not account.is_active
            else None
        ),
        subscription_verified=account.subscription_verified_at is not None,
        portable=account.is_portable,
        last_error=account.last_error,
        went_live_at=account.went_live_at.isoformat() if account.went_live_at else None,
    )


async def _restaurant(db: AsyncSession, restaurant_id: int) -> Restaurant:
    found = (
        await db.execute(select(Restaurant).where(Restaurant.id == restaurant_id))
    ).scalar_one_or_none()
    if found is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Unknown restaurant.")
    return found


@router.get("/connection", response_model=ConnectionOut)
async def get_connection(db: SessionDep, restaurant_id: RestaurantId) -> ConnectionOut:
    """Current state. The console polls this while signup is in flight."""
    return _out(await OnboardingService(db).get(restaurant_id))


@router.post("/connect", response_model=ConnectionOut)
async def connect(
    db: SessionDep, restaurant_id: RestaurantId, user: CurrentUser
) -> ConnectionOut:
    """Start or resume embedded signup.

    Idempotent: a second call reuses the existing app and the unexpired link
    rather than creating another. That is not politeness — Gupshup caps embed
    links at five generations per app, so a console that minted one per click
    would exhaust a restaurant's quota during onboarding.
    """
    restaurant = await _restaurant(db, restaurant_id)
    try:
        account = await OnboardingService(db).connect(
            restaurant, actor=f"console:{user.id}"
        )
    except OnboardingError as exc:
        # 503 for a deployment that is not configured, 502 for a provider that
        # would not cooperate. Different problems, different people to call.
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE
            if exc.permanent
            else status.HTTP_502_BAD_GATEWAY,
            str(exc),
        ) from exc
    return _out(account)


@router.post("/refresh", response_model=ConnectionOut)
async def refresh(
    db: SessionDep, restaurant_id: RestaurantId, user: CurrentUser
) -> ConnectionOut:
    """Poll the provider now, rather than waiting for the reconciler.

    The reconciler is what guarantees an account eventually goes live. This
    exists so a restaurant that has just finished signup sees it within seconds
    instead of watching a spinner for a poll interval.
    """
    account = await OnboardingService(db).get(restaurant_id)
    if account is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This restaurant has no WhatsApp connection yet."
        )
    return _out(
        await OnboardingService(db).poll(account, actor=f"console:{user.id}")
    )


@router.delete("/connection", response_model=ConnectionOut)
async def disconnect(
    db: SessionDep, restaurant_id: RestaurantId, user: CurrentUser
) -> ConnectionOut:
    """Retire the connection. The row and its history are kept, never deleted."""
    account = await OnboardingService(db).get(restaurant_id)
    if account is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "This restaurant has no WhatsApp connection yet."
        )
    return _out(
        await OnboardingService(db).disconnect(account, actor=f"console:{user.id}")
    )


# ---------------------------------------------------------------- catalog


class CatalogDish(BaseModel):
    """One dish's standing with the catalog, named so it can be fixed."""

    retailer_id: str
    name: str
    state: str
    reason: str | None = None


class CatalogOut(BaseModel):
    connected: bool
    catalog_id: str | None = None
    commerce_enabled: bool = False

    synced: int = 0
    # Dishes that are NOT in the catalog, with the reason. This is the whole
    # point of the endpoint: "your catalog is incomplete" without a list is not
    # something a restaurant can act on.
    missing: list[CatalogDish] = []


@router.get("/catalog", response_model=CatalogOut)
async def catalog_state(db: SessionDep, restaurant_id: RestaurantId) -> CatalogOut:
    """What is in the catalog, and which dishes are not.

    Read from `catalog_products` rather than by asking the provider: this is the
    console rendering our own belief, and a page load must not depend on Meta
    being reachable. Drift between the two is the syncer's problem, not the
    console's.
    """
    account = await OnboardingService(db).get(restaurant_id)
    if account is None or not account.catalog_id:
        return CatalogOut(connected=False)

    rows = (
        (
            await db.execute(
                select(CatalogProduct).where(
                    CatalogProduct.restaurant_id == restaurant_id
                )
            )
        )
        .scalars()
        .all()
    )

    names = {
        item.slug: item.name
        for item in (
            await db.execute(
                select(MenuItem).where(MenuItem.restaurant_id == restaurant_id)
            )
        )
        .scalars()
        .all()
    }

    missing = [
        CatalogDish(
            retailer_id=row.retailer_id,
            # A row can outlive its menu item (that is how deletes are
            # detected), so fall back to the id rather than dropping it.
            name=names.get(row.retailer_id, row.retailer_id),
            state=row.state.value,
            reason=(
                "Add a photo to include this dish."
                if row.state is ProductState.excluded_no_image
                else row.error
            ),
        )
        for row in rows
        if row.state is not ProductState.synced
    ]

    return CatalogOut(
        connected=True,
        catalog_id=account.catalog_id,
        commerce_enabled=account.commerce_enabled_at is not None,
        synced=sum(1 for r in rows if r.state is ProductState.synced),
        missing=sorted(missing, key=lambda d: d.name),
    )
