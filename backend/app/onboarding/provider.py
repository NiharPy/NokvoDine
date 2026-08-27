"""What an onboarding provider has to be able to do.

Two implementations, and the ordering between them is the whole point:
`gupshup.py` works today and carries real restaurants; `meta.py` is a stub that
raises until App Review clears. Writing the interface now, with the stub
explicitly refusing, means the direct-to-Meta path is a fill-in rather than a
design exercise conducted under time pressure on approval day.

NO DATABASE IN HERE. A provider talks to its API and returns plain data;
`service.py` owns every write and every event row. That split is what makes the
providers testable without a database and the state machine testable without a
network — and it keeps the audit trail in one place, which matters because that
trail is what a transfer is defended with.
"""

from __future__ import annotations

import abc
from dataclasses import dataclass, field

from app.core.config import settings


class OnboardingError(RuntimeError):
    """Onboarding could not proceed. `permanent` means retrying will not help."""

    def __init__(self, message: str, *, permanent: bool = False) -> None:
        super().__init__(message)
        self.permanent = permanent


@dataclass
class TenantApp:
    """What the provider created to represent one restaurant."""

    app_id: str
    app_token: str = ""


@dataclass
class ProviderState:
    """What the provider currently believes about a tenant's WhatsApp account.

    Every field is optional because this is polled DURING onboarding, when most
    of them are legitimately not known yet. `complete` is the only derived
    judgement, and it is deliberately conservative — see below.
    """

    waba_id: str | None = None
    phone_number_id: str | None = None
    display_phone_number: str | None = None
    verified_name: str | None = None
    meta_business_id: str | None = None
    quality_rating: str | None = None
    messaging_limit: str | None = None

    # `CLOUD_API` for a number Meta hosts for us, or a value naming the
    # WhatsApp Business APP when the restaurant kept its number on the handset
    # and connected it through Coexistence.
    #
    # ASKED FOR SINCE THE FIRST VERSION AND DISCARDED UNTIL 2026-08-27. It is
    # the only server-side way to tell the two apart: the browser is told which
    # path the owner took, and the browser is not evidence — the same rule that
    # governs `waba_id` two fields up.
    platform_type: str | None = None

    healthy: bool = True
    raw: dict = field(default_factory=dict)

    @property
    def complete(self) -> bool:
        """Meta identity is fully established. IDENTITY ONLY — not health.

        `waba_id` AND `phone_number_id`, not either — a WABA with no number
        cannot receive anything, and a number with no WABA cannot be
        subscribed. Promoting on one of them produces an account that looks
        connected in the console and drops every message.

        `healthy` is deliberately NOT folded in here, and the separation is
        load-bearing rather than stylistic. Identity and health answer
        different questions — "has onboarding finished" and "is the account in
        good standing" — and combining them makes an unhealthy account
        indistinguishable from an unfinished one. That conflation had a
        concrete cost: a suspended live account read as incomplete, took the
        still-onboarding branch, and was never suspended at all. Callers gate
        on both, separately.

        `meta_business_id` is NOT required here even though the migration
        preflight requires it. An account that is live but not yet provably
        portable should still take orders; the preflight is where that gap
        becomes a refusal, and it is a better place for it than a diner's
        unanswered message.
        """
        return bool(self.waba_id and self.phone_number_id)


def callback_url() -> str:
    """Where this deployment receives inbound messages from Gupshup.

    Built rather than configured so the path and the token can never drift from
    the route that actually serves them.
    """
    base = (settings.public_base_url or "").rstrip("/")
    if not base:
        raise OnboardingError(
            "public_base_url is unset — cannot register an inbound callback",
            permanent=True,
        )
    if not settings.gupshup_callback_token:
        raise OnboardingError(
            "gupshup_callback_token is unset — the inbound webhook would refuse "
            "every delivery it received",
            permanent=True,
        )
    return f"{base}/api/webhooks/whatsapp/gupshup/{settings.gupshup_callback_token}"


class OnboardingProvider(abc.ABC):
    """Creating and inspecting one tenant's WhatsApp connection."""

    name: str = "provider"

    @property
    @abc.abstractmethod
    def configured(self) -> bool:
        """Whether this provider has the credentials to do anything at all."""

    @abc.abstractmethod
    async def create_tenant_app(self, slug: str, name: str) -> TenantApp:
        """Create the provider-side object representing this restaurant."""

    @abc.abstractmethod
    async def signup_link(self, app_id: str, *, user: str) -> tuple[str, int]:
        """Mint an embedded-signup link. Returns `(link, valid_for_days)`.

        RATE-LIMITED. Callers must not call this to refresh a link that has not
        expired — see `app/channels/gupshup_partner.py`.
        """

    @abc.abstractmethod
    async def poll_status(self, app_id: str) -> ProviderState:
        """What the provider currently knows. The only path to `live`."""

    @abc.abstractmethod
    async def ensure_subscription(self, app_id: str) -> bool:
        """Register our inbound callback, then READ IT BACK.

        Returns True only if the read-back confirms our URL at the right
        version. README §2's first trap: registering a callback and having the
        account deliver to it are separate facts, and the second is the one
        that silently is not true. A provider that returns True without having
        verified is not implementing this method.
        """
