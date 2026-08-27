"""The onboarding state machine.

The test that carries the most weight is
`test_does_not_promote_when_the_subscription_does_not_verify`. Everything else
here is bookkeeping; that one is README §2's first trap, and it is the
difference between a restaurant that works and a restaurant whose console says
"live" while every diner message vanishes.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.models.whatsapp import (
    ChannelProvider,
    ConnectionStatus,
    WhatsAppAccount,
    WhatsAppAccountEvent,
)
from app.onboarding.provider import (
    OnboardingError,
    OnboardingProvider,
    ProviderState,
    TenantApp,
    callback_url,
)
from app.onboarding.reconciler import OnboardingReconciler
from app.onboarding.service import OnboardingService


class FakeProvider(OnboardingProvider):
    """A provider whose every answer the test controls."""

    name = "fake"

    def __init__(self, state: ProviderState | None = None, *, verified: bool = True):
        self.state = state or ProviderState()
        self.verified = verified
        self.apps_created = 0
        self.links_minted = 0
        self.subscription_calls = 0
        self.is_configured = True
        self.fail_with: OnboardingError | None = None

    @property
    def configured(self) -> bool:
        return self.is_configured

    async def create_tenant_app(self, slug: str, name: str) -> TenantApp:
        self.apps_created += 1
        return TenantApp(app_id=f"gs-app-{self.apps_created}", app_token="app-tok")

    async def signup_link(self, app_id: str, *, user: str) -> tuple[str, int]:
        self.links_minted += 1
        return f"https://gupshup.io/embed/{user}", 4

    async def poll_status(self, app_id: str) -> ProviderState:
        if self.fail_with:
            raise self.fail_with
        return self.state

    async def ensure_subscription(self, app_id: str) -> bool:
        self.subscription_calls += 1
        return self.verified


READY = ProviderState(
    waba_id="waba-77",
    phone_number_id="pnid-77",
    display_phone_number="+919000000000",
    verified_name="Spice Route Kitchen",
    meta_business_id="biz-77",
    quality_rating="GREEN",
    messaging_limit="TIER_1K",
    raw={"live": True},
)


@pytest.fixture
def public_url(monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", "https://api.nokvo.test")
    monkeypatch.setattr(settings, "gupshup_callback_token", "tok-abc")


async def _gupshup_account(db, restaurant) -> WhatsAppAccount:
    """A Gupshup account mid-onboarding, ready to be polled.

    This used to be `service.connect(...)`. Embedded Signup is now the only way
    a connection is created (there is no NOKVO-minted signup link any more), so
    the setup is a row rather than a call — but everything BELOW still tests
    `poll()`, whose promotion rule is the thing that actually matters and which
    is unchanged.
    """
    account = WhatsAppAccount(
        restaurant_id=restaurant.id,
        provider=ChannelProvider.gupshup,
        status=ConnectionStatus.link_sent,
        provider_app_id="gs-app-1",
    )
    db.add(account)
    await db.commit()
    await db.refresh(account)
    return account


async def test_callback_url_refuses_when_unconfigured(monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", "")
    with pytest.raises(OnboardingError, match="public_base_url"):
        callback_url()

    monkeypatch.setattr(settings, "public_base_url", "https://api.nokvo.test")
    monkeypatch.setattr(settings, "gupshup_callback_token", "")
    with pytest.raises(OnboardingError, match="gupshup_callback_token"):
        callback_url()


async def test_callback_url_matches_the_route_it_is_served_by(monkeypatch):
    monkeypatch.setattr(settings, "public_base_url", "https://api.nokvo.test/")
    monkeypatch.setattr(settings, "gupshup_callback_token", "tok-abc")
    assert callback_url() == (
        "https://api.nokvo.test/api/webhooks/whatsapp/gupshup/tok-abc"
    )


# ---------------------------------------------------------------------- poll


async def test_incomplete_state_moves_to_awaiting_meta_not_live(
    db, restaurant, crypto_key, public_url
):
    provider = FakeProvider(ProviderState(waba_id="waba-77"))  # no phone number yet
    service = OnboardingService(db, provider)

    account = await _gupshup_account(db, restaurant)
    await service.poll(account, actor="reconciler")

    assert account.status is ConnectionStatus.awaiting_meta
    assert account.went_live_at is None


async def test_a_waba_without_a_phone_number_is_not_complete():
    """Either alone produces an account that cannot carry a conversation."""
    assert ProviderState(waba_id="w").complete is False
    assert ProviderState(phone_number_id="p").complete is False
    assert ProviderState(waba_id="w", phone_number_id="p").complete is True


async def test_promotion_requires_identity_and_a_verified_subscription(
    db, restaurant, crypto_key, public_url
):
    provider = FakeProvider(READY, verified=True)
    service = OnboardingService(db, provider)

    account = await _gupshup_account(db, restaurant)
    await service.poll(account, actor="reconciler")

    assert account.status is ConnectionStatus.live
    assert account.went_live_at is not None
    assert account.subscription_verified_at is not None
    assert account.phone_number_id == "pnid-77"
    assert account.verified_name == "Spice Route Kitchen"
    assert account.quality_rating == "GREEN"


async def test_does_not_promote_when_the_subscription_does_not_verify(
    db, restaurant, crypto_key, public_url
):
    """README §2's trap, as a test.

    Meta identity is fully present — a naive implementation goes live here.
    But our callback does not read back as ours, so every diner message would
    be delivered somewhere else and the console would show a healthy account.
    Refusing to promote is the only safe answer.
    """
    provider = FakeProvider(READY, verified=False)
    service = OnboardingService(db, provider)

    account = await _gupshup_account(db, restaurant)
    await service.poll(account, actor="reconciler")

    assert account.status is not ConnectionStatus.live
    assert account.went_live_at is None
    assert "subscription" in account.last_error


async def test_it_recovers_once_the_subscription_verifies(
    db, restaurant, crypto_key, public_url
):
    """The refusal must be a hold, not a dead end."""
    provider = FakeProvider(READY, verified=False)
    service = OnboardingService(db, provider)

    account = await _gupshup_account(db, restaurant)
    await service.poll(account, actor="reconciler")
    assert account.status is not ConnectionStatus.live

    provider.verified = True
    await service.poll(account, actor="reconciler")
    assert account.status is ConnectionStatus.live
    assert account.last_error is None


async def test_a_sparse_poll_does_not_erase_known_identity(
    db, restaurant, crypto_key, public_url
):
    """Mid-onboarding polls come back partial; blanking a known waba_id would
    un-promote a live restaurant."""
    provider = FakeProvider(READY)
    service = OnboardingService(db, provider)

    account = await _gupshup_account(db, restaurant)
    await service.poll(account, actor="reconciler")
    assert account.waba_id == "waba-77"

    provider.state = ProviderState()  # provider forgets everything
    await service.poll(account, actor="reconciler")

    assert account.waba_id == "waba-77"
    assert account.phone_number_id == "pnid-77"


async def test_an_unhealthy_live_account_is_suspended(
    db, restaurant, crypto_key, public_url
):
    provider = FakeProvider(READY)
    service = OnboardingService(db, provider)
    account = await _gupshup_account(db, restaurant)
    await service.poll(account, actor="reconciler")
    assert account.status is ConnectionStatus.live

    provider.state = ProviderState(
        waba_id="waba-77", phone_number_id="pnid-77", healthy=False
    )
    await service.poll(account, actor="reconciler")
    assert account.status is ConnectionStatus.suspended


async def test_a_suspended_account_recovers_when_health_returns(
    db, restaurant, crypto_key, public_url
):
    """Suspension is a state, not a verdict.

    A quality-rating dip that resolves must bring the restaurant back without
    anyone re-running signup — otherwise a temporary Meta flag becomes a manual
    support ticket.
    """
    provider = FakeProvider(READY)
    service = OnboardingService(db, provider)
    account = await _gupshup_account(db, restaurant)
    await service.poll(account, actor="reconciler")

    provider.state = ProviderState(
        waba_id="waba-77", phone_number_id="pnid-77", healthy=False
    )
    await service.poll(account, actor="reconciler")
    assert account.status is ConnectionStatus.suspended

    provider.state = READY
    await service.poll(account, actor="reconciler")
    assert account.status is ConnectionStatus.live


async def test_an_unhealthy_incomplete_account_is_not_promoted(
    db, restaurant, crypto_key, public_url
):
    """Health and identity are separate gates; neither alone is enough."""
    provider = FakeProvider(
        ProviderState(waba_id="w", phone_number_id="p", healthy=False)
    )
    service = OnboardingService(db, provider)
    account = await _gupshup_account(db, restaurant)
    await service.poll(account, actor="reconciler")

    assert account.status is ConnectionStatus.awaiting_meta


async def test_a_provider_error_is_recorded_and_does_not_change_status(
    db, restaurant, crypto_key, public_url
):
    provider = FakeProvider(READY)
    service = OnboardingService(db, provider)
    account = await _gupshup_account(db, restaurant)

    provider.fail_with = OnboardingError("gupshup unreachable")
    await service.poll(account, actor="reconciler")

    assert account.status is ConnectionStatus.link_sent
    assert "unreachable" in account.last_error


# --------------------------------------------------------------- audit trail


async def test_every_transition_writes_an_event(db, restaurant, crypto_key, public_url):
    """A transfer that cannot be reconstructed is not one you can defend."""
    service = OnboardingService(db, FakeProvider(READY))
    account = await _gupshup_account(db, restaurant)
    await service.poll(account, actor="reconciler")

    events = (
        (
            await db.execute(
                select(WhatsAppAccountEvent)
                .where(WhatsAppAccountEvent.account_id == account.id)
                .order_by(WhatsAppAccountEvent.id)
            )
        )
        .scalars()
        .all()
    )

    # One transition happened here — the promotion — and it is recorded with
    # BOTH ends of the move plus who asked for it. That pairing is the whole
    # claim: a status column alone cannot say what a connection came FROM, and
    # "we moved you and it went fine" is not defensible after the fact.
    assert [e.to_status for e in events] == ["live"]
    assert events[-1].from_status == "link_sent"
    assert events[-1].actor == "reconciler"
    assert events[-1].detail["phone_number_id"] == "pnid-77"


async def test_disconnect_retires_without_deleting(
    db, restaurant, make_account, crypto_key
):
    account = await make_account(restaurant)
    await OnboardingService(db, FakeProvider()).disconnect(account, actor="console:7")

    assert account.status is ConnectionStatus.retired
    # The row and its Meta identifiers survive, which is what explains later
    # what this restaurant was connected to and when.
    still_there = (
        await db.execute(
            select(WhatsAppAccount).where(WhatsAppAccount.id == account.id)
        )
    ).scalar_one()
    assert still_there.waba_id == "waba-1"


# ---------------------------------------------------------------- reconciler


async def test_reconciler_promotes_a_ready_account(
    sessions, db, restaurant, crypto_key, public_url
):
    provider = FakeProvider(READY)
    await _gupshup_account(db, restaurant)

    reconciler = OnboardingReconciler(sessions, provider, idle_seconds=0.01)
    assert await reconciler.drain_once() == 1
    assert reconciler.promoted_count == 1

    account = (
        await db.execute(
            select(WhatsAppAccount).where(
                WhatsAppAccount.restaurant_id == restaurant.id
            )
        )
    ).scalar_one()
    await db.refresh(account)
    assert account.status is ConnectionStatus.live


async def test_reconciler_ignores_terminal_accounts(
    sessions, db, restaurant, other_restaurant, make_account, crypto_key
):
    """Live and retired accounts are not polled — only mid-onboarding ones."""
    await make_account(restaurant, status=ConnectionStatus.live)
    await make_account(other_restaurant, status=ConnectionStatus.retired)

    reconciler = OnboardingReconciler(sessions, FakeProvider(READY), idle_seconds=0.01)
    assert await reconciler.drain_once() == 0


async def test_reconciler_survives_one_tenant_failing(
    sessions, db, restaurant, other_restaurant, crypto_key, public_url
):
    """A single bad tenant must not stop the batch."""
    provider = FakeProvider(READY)
    await _gupshup_account(db, restaurant)
    await _gupshup_account(db, other_restaurant)

    calls = {"n": 0}
    original = provider.poll_status

    async def _sometimes_explode(app_id):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("provider blew up")
        return await original(app_id)

    provider.poll_status = _sometimes_explode

    reconciler = OnboardingReconciler(sessions, provider, idle_seconds=0.01)
    polled = await reconciler.drain_once()

    # One failed, one succeeded — and the loop returned normally.
    assert polled == 1
    assert calls["n"] == 2


async def test_reconciler_respects_the_minimum_interval(
    sessions, db, restaurant, crypto_key, public_url
):
    """A restaurant can wait days in `awaiting_meta`.

    Re-polling it every tick would be pointless load on a rate-limited partner
    API, so an account just polled is skipped until its interval elapses.
    """
    provider = FakeProvider(ProviderState(waba_id="waba-77"))
    await _gupshup_account(db, restaurant)

    reconciler = OnboardingReconciler(sessions, provider, idle_seconds=0.01)
    assert await reconciler.drain_once() == 1
    assert await reconciler.drain_once() == 0
