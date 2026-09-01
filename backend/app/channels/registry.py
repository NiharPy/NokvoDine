"""Which channel sends for this restaurant.

The read side of `whatsapp_accounts.provider`. One function, and the fact that
it is one function is the point: every outbound path in the application asks
this and nothing else, so moving a tenant between providers touches one column
and no call sites.

WHY IT RETURNS A CHANNEL AND NEVER `None`

A restaurant with no connection, an unconfigured credentials key, or a
half-finished onboarding all yield a `NullChannel` carrying the reason. Callers
on the notification path would otherwise each need a null check on the code
that talks to customers, and the one that forgets sends nothing and says
nothing. A `NullChannel` raises a NON-permanent `SendError`, so a queued
notification waits for the connection instead of being marked failed and
discarded.
"""

from __future__ import annotations

import logging
import time

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.channels.base import Channel, NullChannel
from app.channels.gupshup import GupshupChannel
from app.channels.meta import MetaChannel
from app.core import crypto
from app.models.whatsapp import ChannelProvider, WhatsAppAccount

log = logging.getLogger("nokvo.channels.registry")

# Same reasoning as the routing cache: read on every outbound message, changed
# only by onboarding and migration.
_CACHE_TTL_SECONDS = 60.0

_cache: dict[int, tuple[float, Channel]] = {}


def invalidate(restaurant_id: int | None = None) -> None:
    """Drop cached channels. Part of any write that changes a connection."""
    if restaurant_id is None:
        _cache.clear()
    else:
        _cache.pop(restaurant_id, None)


def build_channel(account: WhatsAppAccount) -> Channel:
    """Turn a row into something that can send. Pure — no I/O, no database."""
    if not account.is_active:
        return NullChannel(
            f"restaurant {account.restaurant_id} WhatsApp connection is "
            f"{account.status.value}, not live"
        )

    if not crypto.configured():
        return NullChannel(
            "whatsapp_credentials_key is unset — provider credentials cannot "
            "be decrypted"
        )

    try:
        creds = crypto.decrypt_json(account.credentials_encrypted)
    except crypto.CredentialsUnavailable as exc:
        return NullChannel(str(exc))

    if account.provider is ChannelProvider.gupshup:
        if not (account.provider_app_id and creds.get("app_token")):
            return NullChannel(
                f"restaurant {account.restaurant_id} has no Gupshup app token"
            )
        return GupshupChannel(account.provider_app_id, creds["app_token"])

    if not (creds.get("access_token") and account.phone_number_id):
        return NullChannel(
            f"restaurant {account.restaurant_id} has no Meta access token"
        )
    return MetaChannel(creds["access_token"], account.phone_number_id)


def platform_channel() -> MetaChannel | None:
    """The channel that sends from NOKVO's OWN number, not a restaurant's.

    ⚠️ NO DATABASE AND NO CACHE, because there is no row. Every other channel
    here is built from a `whatsapp_accounts` record belonging to a tenant; the
    platform number belongs to no tenant by definition, and its credentials
    live in the environment. `app/identity/sender.py` already spends the same
    pair for sign-in codes.

    Returns None rather than a `NullChannel` when it is unconfigured: the
    caller has something specific to log — a diner messaged NOKVO's own number
    and nothing answered — and a NullChannel would swallow that into the same
    silence as an offboarded restaurant.
    """
    if not (settings.platform_phone_number_id and settings.platform_access_token):
        return None
    return MetaChannel(
        settings.platform_access_token, settings.platform_phone_number_id
    )


async def provider_for(db: AsyncSession, restaurant_id: int | None) -> Channel:
    """The channel that sends for this restaurant."""
    if restaurant_id is None:
        # Reachable: `Notification.restaurant_id` is nullable because the FK is
        # ON DELETE SET NULL, so a notification can outlive its restaurant.
        return NullChannel("notification has no restaurant to send from")

    now = time.monotonic()
    cached = _cache.get(restaurant_id)
    if cached and now < cached[0]:
        return cached[1]

    account = (
        await db.execute(
            select(WhatsAppAccount).where(
                WhatsAppAccount.restaurant_id == restaurant_id
            )
        )
    ).scalar_one_or_none()

    channel = (
        build_channel(account)
        if account is not None
        else NullChannel(f"restaurant {restaurant_id} has no WhatsApp connection")
    )
    _cache[restaurant_id] = (now + _CACHE_TTL_SECONDS, channel)
    return channel
