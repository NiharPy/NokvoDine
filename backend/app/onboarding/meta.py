"""Direct-to-Meta onboarding. NOT YET IMPLEMENTED, deliberately.

Embedded Signup requires Advanced `whatsapp_business_management`, which is
exactly the permission that has been PENDING since 2026-08-16 (README §7). This
module exists as a stub rather than as absent code for two reasons: it keeps
the interface honest — `OnboardingProvider` was designed against two
implementations, not one — and it makes the blocked step a named, refusing
object rather than something to be discovered on approval day.

When approval lands, the four steps are already written down in README §7, and
the THIRD is the one that silently gets skipped:

  1. Exchange the `code` from `FB.login` for a business access token.
  2. Register the phone number: POST /{phone-number-id}/register
  3. POST /{waba-id}/subscribed_apps  — subscribe the WABA to NOKVO Dine.
  4. Persist waba_id + phone_number_id so inbound webhooks resolve a tenant.

Step 3 is README §2's trap. `ensure_subscription` must read
GET /{waba-id}/subscribed_apps back and assert NOKVO is in the list, exactly as
the Gupshup implementation does — not fire and forget.
"""

from __future__ import annotations

from app.onboarding.provider import (
    OnboardingError,
    OnboardingProvider,
    ProviderState,
    TenantApp,
)

_REASON = (
    "direct-to-Meta onboarding needs Advanced whatsapp_business_management, "
    "which is still PENDING App Review (app 1380264684311808). Restaurants "
    "onboard through Gupshup until it clears — see README §36."
)


class MetaOnboardingProvider(OnboardingProvider):
    name = "meta_cloud"

    @property
    def configured(self) -> bool:
        return False

    async def create_tenant_app(self, slug: str, name: str) -> TenantApp:
        raise OnboardingError(_REASON, permanent=True)

    async def signup_link(self, app_id: str, *, user: str) -> tuple[str, int]:
        raise OnboardingError(_REASON, permanent=True)

    async def poll_status(self, app_id: str) -> ProviderState:
        raise OnboardingError(_REASON, permanent=True)

    async def ensure_subscription(self, app_id: str) -> bool:
        raise OnboardingError(_REASON, permanent=True)
