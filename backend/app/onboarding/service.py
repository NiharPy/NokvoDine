"""The onboarding state machine, and the only place connections are written.

Every status change goes through `_transition`, which writes the row and an
audit event in the same transaction. That is not bookkeeping discipline for its
own sake: a connection controls a restaurant's ability to talk to its own
customers, and "we moved you and it went fine" cannot be established after the
fact from a mutable status column.

THE PROMOTION RULE, which is the one thing in this file to get right:

    An account becomes `live` only when the provider reports a WABA and a
    phone number AND our inbound subscription reads back as ours.

Both halves are required. Meta identity without a verified subscription is an
account that looks connected in the console and drops every message a diner
sends — README §2's first trap, which cost hours once because a saved callback
URL in a dashboard is not evidence that deliveries arrive.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import registry, routing
from app.core import crypto
from app.core.config import settings
from app.models.restaurant import Restaurant
from app.models.whatsapp import (
    ChannelProvider,
    ConnectionStatus,
    WhatsAppAccount,
    WhatsAppAccountEvent,
)
from app.onboarding.gupshup import GupshupOnboardingProvider
from app.onboarding.meta import MetaOnboardingProvider
from app.onboarding.provider import OnboardingError, OnboardingProvider, ProviderState

log = logging.getLogger("nokvo.onboarding")


def provider_for(name: ChannelProvider) -> OnboardingProvider:
    if name is ChannelProvider.gupshup:
        return GupshupOnboardingProvider()
    return MetaOnboardingProvider()


def _now() -> datetime:
    return datetime.now(UTC)


class OnboardingService:
    """Connect a restaurant, and drive it to `live`."""

    def __init__(self, db: AsyncSession, provider: OnboardingProvider | None = None):
        self._db = db
        self._override = provider

    def _provider(self, account: WhatsAppAccount) -> OnboardingProvider:
        return self._override or provider_for(account.provider)

    # ------------------------------------------------------------ transitions
    async def _transition(
        self,
        account: WhatsAppAccount,
        to_status: ConnectionStatus,
        *,
        actor: str,
        detail: dict | None = None,
        to_provider: ChannelProvider | None = None,
    ) -> None:
        """Move an account, and record that it moved. Never one without the other."""
        from_status = account.status
        from_provider = account.provider

        account.status = to_status
        if to_provider is not None:
            account.provider = to_provider
        account.updated_at = _now()

        self._db.add(
            WhatsAppAccountEvent(
                account_id=account.id,
                restaurant_id=account.restaurant_id,
                from_status=from_status.value if from_status else None,
                to_status=to_status.value,
                from_provider=from_provider.value if from_provider else None,
                to_provider=(to_provider or from_provider).value,
                actor=actor,
                detail=detail,
            )
        )

        # A cached channel or tenant mapping that outlives a transition routes
        # live traffic by stale rules. Invalidated here rather than left to
        # callers, because "the caller remembers" is how a cutover produces a
        # window where messages go to the old provider.
        registry.invalidate(account.restaurant_id)
        routing.invalidate(account.phone_number_id)

    # ---------------------------------------------------------------- reading
    async def get(self, restaurant_id: int) -> WhatsAppAccount | None:
        return (
            await self._db.execute(
                select(WhatsAppAccount).where(
                    WhatsAppAccount.restaurant_id == restaurant_id
                )
            )
        ).scalar_one_or_none()

    # ---------------------------------------------------------------- connect
    async def connect(self, restaurant: Restaurant, *, actor: str) -> WhatsAppAccount:
        """Start or resume onboarding. Idempotent by design.

        A restaurant clicking Connect twice, or refreshing the console, must
        not create a second Gupshup app or burn an embed-link generation. Each
        step is therefore guarded by whether its result is already on the row.
        """
        if not crypto.configured():
            raise OnboardingError(
                "whatsapp_credentials_key is unset — refusing to onboard, "
                "because the provider token could not be stored encrypted",
                permanent=True,
            )

        account = await self.get(restaurant.id)
        if account is None:
            account = WhatsAppAccount(
                restaurant_id=restaurant.id,
                provider=ChannelProvider(settings.whatsapp_provider_default),
                status=ConnectionStatus.pending,
            )
            self._db.add(account)
            await self._db.flush()
            await self._transition(
                account, ConnectionStatus.pending, actor=actor, detail={"created": True}
            )

        if account.status in (ConnectionStatus.live, ConnectionStatus.migrating):
            # Already connected. Returning it unchanged is the right answer to
            # "connect" — re-running signup on a live account would put a
            # working restaurant back into an onboarding state.
            return account

        provider = self._provider(account)
        if not provider.configured:
            raise OnboardingError(
                f"{provider.name} onboarding is not configured on this deployment",
                permanent=True,
            )

        creds = crypto.decrypt_json(account.credentials_encrypted)

        if not account.provider_app_id:
            app = await provider.create_tenant_app(restaurant.slug, restaurant.name)
            account.provider_app_id = app.app_id
            if app.app_token:
                creds["app_token"] = app.app_token
                account.credentials_encrypted = crypto.encrypt_json(creds)
            log.info(
                "created %s app %s for restaurant %s",
                provider.name, app.app_id, restaurant.slug,
            )

        # Registered BEFORE the restaurant is sent to Meta, so that the first
        # message after signup has somewhere to arrive. Not fatal if it fails
        # here — the reconciler re-attempts it, and it is re-verified before
        # anything is promoted to live.
        try:
            account.subscribed_at = _now()
            if await provider.ensure_subscription(account.provider_app_id):
                account.subscription_verified_at = _now()
        except OnboardingError as exc:
            account.last_error = str(exc)[:500]
            log.warning("subscription not established yet for %s: %s", restaurant.slug, exc)

        if not self._link_is_fresh(account):
            # THE RATE-LIMITED CALL. Guarded by expiry rather than minted per
            # request: Gupshup allows 5 fresh links per app, which a console
            # that regenerated on every page load would exhaust in a morning.
            link, valid_days = await provider.signup_link(
                account.provider_app_id, user=restaurant.slug
            )
            account.embed_link = link
            account.embed_link_expires_at = _now() + timedelta(days=valid_days)

        await self._transition(
            account,
            ConnectionStatus.link_sent,
            actor=actor,
            detail={"provider_app_id": account.provider_app_id},
        )
        await self._db.commit()
        await self._db.refresh(account)
        return account

    @staticmethod
    def _link_is_fresh(account: WhatsAppAccount) -> bool:
        if not account.embed_link or not account.embed_link_expires_at:
            return False
        expires = account.embed_link_expires_at
        if expires.tzinfo is None:
            expires = expires.replace(tzinfo=UTC)
        return expires > _now()

    # ------------------------------------------------------------------- poll
    async def poll(self, account: WhatsAppAccount, *, actor: str) -> WhatsAppAccount:
        """Ask the provider where onboarding got to, and promote if it is done.

        This is how an account reaches `live`. Gupshup documents no completion
        webhook, so nothing else can move it.
        """
        provider = self._provider(account)
        if not account.provider_app_id:
            return account

        account.polled_at = _now()
        try:
            state = await provider.poll_status(account.provider_app_id)
        except OnboardingError as exc:
            account.last_error = str(exc)[:500]
            await self._db.commit()
            log.warning("poll failed for restaurant %s: %s", account.restaurant_id, exc)
            return account

        previous_phone_id = account.phone_number_id
        self._apply(account, state)
        account.last_provider_state = state.raw or None
        account.last_error = None

        # HEALTH IS CHECKED BEFORE COMPLETENESS, and the order matters. An
        # unhealthy account still reports full identity, so testing
        # completeness first sends a suspended restaurant down the
        # still-onboarding branch and it is never suspended at all.
        if not state.healthy and account.status is ConnectionStatus.live:
            await self._transition(
                account,
                ConnectionStatus.suspended,
                actor=actor,
                detail={"reason": "provider reports the account is not healthy"},
            )
            await self._commit(previous_phone_id, account)
            return account

        if not state.complete or not state.healthy:
            if account.status is ConnectionStatus.link_sent:
                await self._transition(
                    account, ConnectionStatus.awaiting_meta, actor=actor
                )
            await self._commit(previous_phone_id, account)
            return account

        if account.status is ConnectionStatus.live:
            await self._commit(previous_phone_id, account)
            return account

        # THE PROMOTION. Identity is not enough — the subscription has to read
        # back as ours, or this account goes live and silently drops every
        # inbound message.
        try:
            verified = await provider.ensure_subscription(account.provider_app_id)
        except OnboardingError as exc:
            account.last_error = str(exc)[:500]
            await self._commit(previous_phone_id, account)
            return account

        if not verified:
            account.last_error = (
                "provider identity is ready but our inbound subscription does "
                "not read back as ours — not promoting to live"
            )
            log.error(
                "restaurant %s: refusing to promote, subscription unverified",
                account.restaurant_id,
            )
            await self._commit(previous_phone_id, account)
            return account

        account.subscription_verified_at = _now()
        account.went_live_at = _now()
        await self._transition(
            account,
            ConnectionStatus.live,
            actor=actor,
            detail={
                "waba_id": account.waba_id,
                "phone_number_id": account.phone_number_id,
                "portable": account.is_portable,
            },
        )
        log.info(
            "restaurant %s is live on %s (%s)",
            account.restaurant_id, account.provider.value, account.display_phone_number,
        )
        await self._commit(previous_phone_id, account)
        return account

    @staticmethod
    def _apply(account: WhatsAppAccount, state: ProviderState) -> None:
        """Copy what the provider knows onto the row, without erasing what we have.

        Only overwrites with a truthy value. A poll that comes back sparse —
        which happens mid-onboarding — must not blank a `waba_id` that a
        previous poll established.
        """
        for column, value in (
            ("waba_id", state.waba_id),
            ("phone_number_id", state.phone_number_id),
            ("display_phone_number", state.display_phone_number),
            ("verified_name", state.verified_name),
            ("meta_business_id", state.meta_business_id),
            ("quality_rating", state.quality_rating),
            ("messaging_limit", state.messaging_limit),
        ):
            if value:
                setattr(account, column, value)

    async def _commit(self, previous_phone_id: str | None, account: WhatsAppAccount):
        await self._db.commit()
        # The number can APPEAR for the first time on this poll, so the cache
        # has to be cleared for both the old key and the new one. Missing this
        # means a freshly-live restaurant's first messages resolve to nothing
        # for a minute — which looks exactly like the bot being broken.
        routing.invalidate(previous_phone_id)
        routing.invalidate(account.phone_number_id)
        registry.invalidate(account.restaurant_id)

    # --------------------------------------------------------------- disconnect
    async def disconnect(self, account: WhatsAppAccount, *, actor: str) -> WhatsAppAccount:
        """Retire a connection. The row is kept, never deleted.

        Deleting would discard the audit trail and the Meta identifiers, which
        are exactly what is needed to explain later what a restaurant was
        connected to and when.
        """
        await self._transition(account, ConnectionStatus.retired, actor=actor)
        await self._db.commit()
        await self._db.refresh(account)
        return account
