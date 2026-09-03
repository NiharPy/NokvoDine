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
from app.core.audit import record
from app.core.db import get_session
from app.schemas.whatsapp import ConnectionOut, connection_out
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


@router.get("/connection", response_model=ConnectionOut)
async def get_connection(db: SessionDep, restaurant_id: RestaurantId) -> ConnectionOut:
    """Current state. The console polls this while signup is in flight."""
    return connection_out(await OnboardingService(db).get(restaurant_id))


class BotSwitchIn(BaseModel):
    bot_enabled: bool


@router.patch("/bot", response_model=ConnectionOut)
async def set_bot_enabled(
    body: BotSwitchIn,
    db: SessionDep,
    restaurant_id: RestaurantId,
    user: CurrentUser,
) -> ConnectionOut:
    """The owner's own kill switch for the WhatsApp bot.

    NOT a fourth door into onboarding — see the comment below on why the three
    that used to be here were removed. This changes no `ConnectionStatus`,
    calls no Graph API, and cannot connect, migrate or retire a number; it
    flips one boolean an owner is entitled to flip without a NOKVO rep in the
    loop, exactly as freely as they can read `GET /connection` above.

    409 when there is no account row yet — nothing to switch before WhatsApp
    is connected at all.
    """
    account = (
        await db.execute(
            select(WhatsAppAccount).where(
                WhatsAppAccount.restaurant_id == restaurant_id
            )
        )
    ).scalar_one_or_none()
    if account is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "WhatsApp is not connected yet."
        )

    if account.bot_enabled != body.bot_enabled:
        record(
            db,
            actor=user,
            action="whatsapp_account.bot_enabled_changed",
            target_type="whatsapp_account",
            target_id=account.id,
            detail={
                "bot_enabled": {
                    "from": str(account.bot_enabled),
                    "to": str(body.bot_enabled),
                }
            },
        )
        account.bot_enabled = body.bot_enabled
        await db.commit()
        await db.refresh(account)
    return connection_out(account)


# THE MERCHANT CANNOT CONNECT, REFRESH OR DISCONNECT. Those three routes lived
# here and are gone.
#
# Onboarding happens in exactly one place now: a NOKVO rep runs Meta's Embedded
# Signup with the owner, at `POST /api/admin/restaurants/onboard`. Leaving a
# second path into the same state machine would have meant an owner could
# retire their own connection mid-service, or start a signup the rep is already
# running — and "only through Embedded Signup" is not a claim you can make with
# two doors.
#
# What survives is READ. An owner is entitled to know whether their number is
# live, which is what `GET /connection` above answers.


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
