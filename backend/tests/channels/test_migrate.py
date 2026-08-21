"""The cutover, and everything that stops it.

Most of these assert a REFUSAL, and that is the right emphasis. This code path
can take a restaurant off the air; the tests worth having are the ones proving
it declines to.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.core.config import settings
from app.models.order import Order, OrderStatus
from app.models.whatsapp import (
    ChannelProvider,
    ConnectionStatus,
    OnboardingMethod,
    WhatsAppAccountEvent,
)
from app.onboarding.migrate import migrate, preflight

META = ChannelProvider.meta_cloud


@pytest.fixture
def approved(monkeypatch):
    """Pretend NOKVO's Meta app cleared App Review."""
    monkeypatch.setattr(settings, "meta_tech_provider_ready", True)


def codes(plan) -> set[str]:
    return {b.code for b in plan.blockers}


# ----------------------------------------------------------------- refusals


async def test_refuses_while_the_meta_app_is_not_approved(
    db, restaurant, make_account, crypto_key
):
    """The headline refusal, and the one that is true today.

    Everything else about this account is perfect. `meta_tech_provider_ready`
    is False because App Review is still PENDING, so the cutover is refused —
    and the reason names the flag rather than saying "not ready".
    """
    account = await make_account(restaurant)
    plan = await preflight(db, account, META)

    assert not plan.ready
    assert "meta-not-approved" in codes(plan)
    assert "1380264684311808" in str(plan.blockers[0])


async def test_refuses_an_obo_account_and_says_why(
    db, restaurant, make_account, crypto_key, approved
):
    """An OBO WABA is a migration project, not a cutover.

    Treating one as the other is how a restaurant's number ends up in a
    half-finished state between two BSPs.
    """
    account = await make_account(
        restaurant, onboarding_method=OnboardingMethod.obo
    )
    plan = await preflight(db, account, META)

    assert "obo-account" in codes(plan)
    assert "phone-number migration" in str(
        next(b for b in plan.blockers if b.code == "obo-account")
    )


async def test_refuses_without_proof_the_waba_belongs_to_the_restaurant(
    db, restaurant, make_account, crypto_key, approved
):
    account = await make_account(restaurant, meta_business_id=None)
    assert "no-business-id" in codes(await preflight(db, account, META))


async def test_refuses_without_a_destination_credential(
    db, restaurant, make_account, crypto_key, approved
):
    """The restaurant has not granted NOKVO access yet."""
    account = await make_account(restaurant, access_token="")
    assert "no-destination-credential" in codes(await preflight(db, account, META))


async def test_refuses_while_orders_are_in_the_kitchen(
    db, restaurant, make_account, crypto_key, approved
):
    """Real food is being cooked. A lost message here costs a dinner."""
    account = await make_account(restaurant)
    db.add(
        Order(
            restaurant_id=restaurant.id,
            code="ND990001",
            diner_wa_id="919000000001",
            status=OrderStatus.preparing,
            subtotal_paise=32000,
            tax_paise=1600,
            delivery_paise=3900,
            total_paise=37500,
        )
    )
    await db.commit()

    plan = await preflight(db, account, META)
    assert "orders-in-flight" in codes(plan)


async def test_a_completed_order_does_not_block(
    db, restaurant, make_account, crypto_key, approved
):
    """Only orders still happening matter — history must not freeze a tenant."""
    account = await make_account(restaurant)
    db.add(
        Order(
            restaurant_id=restaurant.id,
            code="ND990002",
            diner_wa_id="919000000001",
            status=OrderStatus.completed,
            subtotal_paise=32000,
            tax_paise=1600,
            delivery_paise=3900,
            total_paise=37500,
        )
    )
    await db.commit()

    assert "orders-in-flight" not in codes(await preflight(db, account, META))


async def test_refuses_a_connection_that_is_not_live(
    db, restaurant, make_account, crypto_key, approved
):
    account = await make_account(restaurant, status=ConnectionStatus.awaiting_meta)
    assert "not-live" in codes(await preflight(db, account, META))


async def test_refuses_a_no_op_migration(
    db, restaurant, make_account, crypto_key, approved
):
    account = await make_account(restaurant, provider=META)
    assert "already-there" in codes(await preflight(db, account, META))


async def test_every_blocker_is_reported_not_just_the_first(
    db, restaurant, make_account, crypto_key
):
    """One run must tell an operator everything to fix.

    Reporting only the first turns a migration into a guessing game played one
    round-trip at a time.
    """
    account = await make_account(
        restaurant,
        status=ConnectionStatus.awaiting_meta,
        onboarding_method=OnboardingMethod.obo,
        meta_business_id=None,
        access_token="",
    )
    plan = await preflight(db, account, META)

    assert codes(plan) >= {
        "not-live",
        "meta-not-approved",
        "obo-account",
        "no-business-id",
        "no-destination-credential",
    }


# ------------------------------------------------------------------ dry run


async def test_dry_run_changes_nothing_even_when_ready(
    db, restaurant, make_account, crypto_key, approved
):
    account = await make_account(restaurant)
    plan = await migrate(db, account, META, actor="migrate-cli", dry_run=True)

    assert plan.ready
    assert account.provider is ChannelProvider.gupshup
    assert account.migrated_at is None
    events = (
        (
            await db.execute(
                select(WhatsAppAccountEvent).where(
                    WhatsAppAccountEvent.account_id == account.id
                )
            )
        )
        .scalars()
        .all()
    )
    assert events == []


async def test_dry_run_is_the_default(db, restaurant, make_account, crypto_key, approved):
    """A function that can take a restaurant off the air must not do it by default."""
    account = await make_account(restaurant)
    await migrate(db, account, META, actor="migrate-cli")
    assert account.provider is ChannelProvider.gupshup


async def test_the_plan_explains_the_steps(
    db, restaurant, make_account, crypto_key, approved
):
    account = await make_account(restaurant)
    plan = await preflight(db, account, META)
    joined = "\n".join(plan.steps)

    # The §2 trap must be visible in the runbook the operator reads.
    assert "READ IT BACK" in joined
    assert "uq_processed_provider_msg_id" in joined


# ------------------------------------------------------------------ commit


async def test_a_committed_migration_flips_the_provider_and_audits_it(
    db, restaurant, make_account, crypto_key, approved
):
    account = await make_account(restaurant)
    plan = await migrate(db, account, META, actor="migrate-cli", dry_run=False)

    assert plan.ready
    assert account.provider is META
    assert account.status is ConnectionStatus.live
    assert account.migrated_at is not None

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
    # `migrating` is passed THROUGH, not skipped — the trail shows the tenant
    # was mid-cutover, which is what explains any message oddity in the window.
    assert [e.to_status for e in events] == ["migrating", "live"]
    assert events[-1].from_provider == "gupshup"
    assert events[-1].to_provider == "meta_cloud"
    assert events[-1].actor == "migrate-cli"


async def test_a_blocked_migration_commits_nothing(
    db, restaurant, make_account, crypto_key
):
    """Not approved, and --commit passed anyway. Nothing may move."""
    account = await make_account(restaurant)
    plan = await migrate(db, account, META, actor="migrate-cli", dry_run=False)

    assert not plan.ready
    assert account.provider is ChannelProvider.gupshup
    assert account.migrated_at is None


async def test_the_tenant_keeps_resolving_and_sending_after_the_flip(
    db, restaurant, make_account, crypto_key, approved
):
    """The whole promise: a migrated restaurant is still on the air.

    `live` is ACTIVE, so inbound still resolves and the registry now hands out
    a Meta channel instead of a Gupshup one — with no change anywhere above.
    """
    from app.channels import registry, routing
    from app.channels.meta import MetaChannel

    account = await make_account(restaurant, phone_number_id="pnid-move")
    assert await routing.resolve_tenant(db, "pnid-move") == restaurant.id

    await migrate(db, account, META, actor="migrate-cli", dry_run=False)

    assert await routing.resolve_tenant(db, "pnid-move") == restaurant.id
    assert isinstance(await registry.provider_for(db, restaurant.id), MetaChannel)
