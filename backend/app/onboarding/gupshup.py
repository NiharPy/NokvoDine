"""Embedded signup through Gupshup.

Thin over `app/channels/gupshup_partner.py` — this module's job is to translate
partner-API shapes into the provider interface and to hold the one piece of
judgement the client deliberately does not: what "verified" means.
"""

from __future__ import annotations

import logging

from app.channels.gupshup_partner import (
    GupshupPartnerClient,
    PartnerError,
    get_partner_client,
)
from app.core.config import settings
from app.onboarding.provider import (
    OnboardingError,
    OnboardingProvider,
    ProviderState,
    TenantApp,
    callback_url,
)

log = logging.getLogger("nokvo.onboarding.gupshup")

# Gupshup states the signed link is valid for 5 days. Stored as 4 so a link is
# replaced before it expires rather than after a restaurant has clicked a dead
# one — the generation cap makes a wasted link cheap and a dead link expensive.
LINK_VALID_DAYS = 4

SUBSCRIPTION_TAG = "nokvo-dine"


class GupshupOnboardingProvider(OnboardingProvider):
    name = "gupshup"

    def __init__(self, client: GupshupPartnerClient | None = None) -> None:
        self._client = client or get_partner_client()

    @property
    def configured(self) -> bool:
        return self._client.configured

    async def create_tenant_app(self, slug: str, name: str) -> TenantApp:
        # App names are global within the partner account, so the slug alone
        # would collide with any other partner's restaurant of the same name.
        app_name = f"{settings.gupshup_app_name_prefix}-{slug}"[:60]
        try:
            created = await self._client.create_app(app_name)
            app_id = created["app_id"]
            # Fetched immediately and stored encrypted, so the SEND path never
            # needs the partner credential. A leaked app token can message one
            # restaurant's diners; a leaked partner token can create and
            # destroy every tenant.
            token = await self._client.app_token(app_id)
        except PartnerError as exc:
            raise OnboardingError(str(exc), permanent=exc.permanent) from exc
        return TenantApp(app_id=app_id, app_token=token)

    async def signup_link(self, app_id: str, *, user: str) -> tuple[str, int]:
        try:
            link = await self._client.signup_link(app_id, user=user)
        except PartnerError as exc:
            raise OnboardingError(str(exc), permanent=exc.permanent) from exc
        return link, LINK_VALID_DAYS

    async def poll_status(self, app_id: str) -> ProviderState:
        try:
            details = await self._client.app_details(app_id)
        except PartnerError as exc:
            raise OnboardingError(str(exc), permanent=exc.permanent) from exc

        return ProviderState(
            waba_id=details.get("waba_id"),
            phone_number_id=details.get("phone_number_id"),
            display_phone_number=details.get("display_phone_number"),
            verified_name=details.get("verified_name"),
            meta_business_id=details.get("meta_business_id"),
            quality_rating=details.get("quality_rating"),
            messaging_limit=details.get("messaging_limit"),
            healthy=bool(details.get("healthy", True)),
            raw=details.get("raw") or {},
        )

    async def ensure_subscription(self, app_id: str) -> bool:
        """Register the v3 callback, then read it back. See the ABC's docstring.

        The read-back is not defensive programming. On 2026-08-16 webhooks
        failed silently for hours because the WABA was subscribed to Meta's own
        1P app rather than to NOKVO Dine — every dashboard showed a callback
        URL saved, and none of them showed that it was not ours. The only
        evidence that would have caught it is the list this reads.
        """
        url = callback_url()
        try:
            if await self._client.subscription_matches(app_id, url):
                return True

            await self._client.set_subscription(app_id, url, tag=SUBSCRIPTION_TAG)
            # Deliberately re-read rather than trusting the write's 200. That
            #200 means "we accepted your request", which is a different claim
            # from "deliveries will arrive at your URL".
            verified = await self._client.subscription_matches(app_id, url)
        except PartnerError as exc:
            raise OnboardingError(str(exc), permanent=exc.permanent) from exc

        if not verified:
            log.error(
                "app %s: subscription was accepted but does not read back as "
                "ours at v3 — inbound messages would be silently dropped",
                app_id,
            )
        return verified
