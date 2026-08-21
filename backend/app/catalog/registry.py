"""Which catalog provider writes for a given tenant.

Mirrors `app/channels/registry.py`, and reads the same per-tenant column: a
restaurant's catalog is managed by whoever carries its messages. Keeping the
two aligned means a provider cutover moves both at once rather than leaving a
tenant messaging through one provider and syncing through another.

Returns `None` rather than a null object, unlike the channel registry. The
difference is deliberate: an unsendable message must WAIT (so `NullChannel`
raises a retryable error and the notification queues), whereas an unsyncable
catalog should simply not be attempted. There is no diner on the other end of a
sync.
"""

from __future__ import annotations

import logging

from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.gupshup import GupshupCatalogProvider
from app.catalog.meta import MetaCatalogProvider
from app.catalog.provider import CatalogProvider
from app.core import crypto
from app.models.whatsapp import ChannelProvider, WhatsAppAccount

log = logging.getLogger("nokvo.catalog.registry")


def provider_for(account: WhatsAppAccount) -> CatalogProvider | None:
    """The catalog provider for this connection, or None if there is none.

    Pure — no I/O — so the syncer can decide whether a restaurant is worth
    visiting before opening anything.
    """
    if not account.catalog_id or not account.is_active:
        return None

    if account.provider is ChannelProvider.gupshup:
        # Refuses on use, loudly and with the reason. Returned rather than
        # None so the failure is a recorded `CatalogUnavailable` on the
        # restaurant's rows instead of a silent no-op nobody can explain.
        return GupshupCatalogProvider()

    if not crypto.configured():
        return None
    try:
        creds = crypto.decrypt_json(account.credentials_encrypted)
    except crypto.CredentialsUnavailable as exc:
        log.error("cannot read credentials for restaurant %s: %s",
                  account.restaurant_id, exc)
        return None

    token = creds.get("access_token")
    return MetaCatalogProvider(token) if token else None


async def provider_for_restaurant(
    db: AsyncSession, restaurant_id: int
) -> CatalogProvider | None:
    from sqlalchemy import select

    account = (
        await db.execute(
            select(WhatsAppAccount).where(
                WhatsAppAccount.restaurant_id == restaurant_id
            )
        )
    ).scalar_one_or_none()
    return provider_for(account) if account else None
