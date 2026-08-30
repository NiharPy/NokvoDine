"""Moving one restaurant from one provider to another.

THE DESIGN GOAL IS THAT THIS IS BORING. A restaurant's WhatsApp connection is
how it takes orders; a migration that is exciting is a migration that lost
someone's dinner. Everything here exists to make the interesting parts happen
before anything is touched.

WHY THE CUTOVER IS CHEAP AT ALL

Restaurants onboard through embedded signup into THEIR OWN Meta Business
portfolio, with Gupshup as a connected solution partner rather than the owner.
So moving off Gupshup is:

    add NOKVO as a second solution partner  →  subscribe  →  flip a column

and NOT a phone-number migration, which is what a BSP-owned (OBO) WABA would
have required: two-factor disabled, coordination with the losing BSP, templates
re-approved unless already APPROVED and GREEN, and a real window where the
number works for nobody. `preflight` refuses to treat one as the other.

ZERO DOWNTIME COMES FROM A MECHANISM THAT ALREADY EXISTED

During the overlap both providers may deliver the same `wamid`. The unique
constraint `uq_processed_provider_msg_id` on
`processed_messages.provider_message_id` makes the second delivery a no-op —
and it is deliberately NOT scoped by restaurant, so it holds "even if [a
message] somehow arrived addressed to two tenants". Nothing new was needed for
this, which is why the cutover does not have to be instantaneous and can be
watched instead of rushed.

REFUSING IS THE FEATURE. `preflight` returns every blocker it finds rather than
the first, so one run tells an operator everything to fix. `migrate` refuses
outright if any remain. There is no force flag: a migration that has to be
forced is one whose preconditions were wrong, and the fix is the precondition.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
from dataclasses import dataclass, field

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import crypto
from app.core.config import settings
from app.core.db import SessionLocal
from app.models.order import IN_FLIGHT as _IN_FLIGHT
from app.models.order import Order
from app.models.restaurant import Restaurant
from app.models.whatsapp import (
    ChannelProvider,
    ConnectionStatus,
    OnboardingMethod,
    WhatsAppAccount,
)
from app.onboarding.service import OnboardingService

log = logging.getLogger("nokvo.onboarding.migrate")

# Orders whose diner is mid-conversation about food that is actually happening.
# Migrating under them is the one case where a lost message costs real money
# and real food, so it is a blocker rather than a warning.
# Re-exported rather than redefined: `app/models/order.py` derives it from
# `LIFECYCLE`, so a new kitchen state joins this set on its own. Spelled out
# here it missed `ready` the day that was added, and a migration would have run
# under an order whose food was already cooked.
IN_FLIGHT = _IN_FLIGHT


@dataclass
class Blocker:
    code: str
    detail: str

    def __str__(self) -> str:
        return f"[{self.code}] {self.detail}"


@dataclass
class PortabilityPlan:
    restaurant_slug: str
    from_provider: ChannelProvider
    to_provider: ChannelProvider
    blockers: list[Blocker] = field(default_factory=list)
    steps: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return not self.blockers


async def preflight(
    db: AsyncSession, account: WhatsAppAccount, to_provider: ChannelProvider
) -> PortabilityPlan:
    """Everything that must be true, checked before anything is changed."""
    restaurant = (
        await db.execute(
            select(Restaurant).where(Restaurant.id == account.restaurant_id)
        )
    ).scalar_one()

    plan = PortabilityPlan(
        restaurant_slug=restaurant.slug,
        from_provider=account.provider,
        to_provider=to_provider,
    )

    if account.provider is to_provider:
        plan.blockers.append(
            Blocker("already-there", f"already on {to_provider.value}")
        )
        return plan

    if account.status is not ConnectionStatus.live:
        plan.blockers.append(
            Blocker(
                "not-live",
                f"connection is {account.status.value}; only a live connection "
                "can be migrated",
            )
        )

    # ---- the approval gate
    if to_provider is ChannelProvider.meta_cloud and not settings.meta_tech_provider_ready:
        plan.blockers.append(
            Blocker(
                "meta-not-approved",
                "NOKVO's Meta app is not approved for production "
                "(meta_tech_provider_ready is False). Advanced "
                "whatsapp_business_messaging and whatsapp_business_management "
                "must be APPROVED for app 1380264684311808 first — check the "
                "dashboard, not devtools_app_review (README §2).",
            )
        )

    # ---- portability: a cutover, or a migration project?
    if account.onboarding_method is not OnboardingMethod.embedded_signup:
        plan.blockers.append(
            Blocker(
                "obo-account",
                "this WABA was onboarded on-behalf-of, so it is owned by the "
                "BSP. Moving it needs a phone-number migration (2FA disabled, "
                "coordination with the losing BSP, template re-approval), not "
                "this cutover.",
            )
        )
    if not account.meta_business_id:
        plan.blockers.append(
            Blocker(
                "no-business-id",
                "meta_business_id is unset, so there is no evidence the WABA "
                "belongs to the restaurant rather than to the BSP. Poll the "
                "connection until it is known.",
            )
        )
    if not account.waba_id:
        plan.blockers.append(Blocker("no-waba", "waba_id is unset"))
    if not account.phone_number_id:
        plan.blockers.append(
            Blocker("no-phone-number-id", "phone_number_id is unset")
        )

    # ---- can the destination actually send?
    if not crypto.configured():
        plan.blockers.append(
            Blocker(
                "no-credentials-key",
                "whatsapp_credentials_key is unset, so the destination "
                "credential cannot be stored",
            )
        )
    else:
        creds = crypto.decrypt_json(account.credentials_encrypted)
        needed = (
            "access_token" if to_provider is ChannelProvider.meta_cloud else "app_token"
        )
        if not creds.get(needed):
            plan.blockers.append(
                Blocker(
                    "no-destination-credential",
                    f"no {needed} stored for {to_provider.value}; the "
                    "restaurant must grant NOKVO access to its WABA first",
                )
            )

    # ---- nothing in the kitchen right now
    in_flight = (
        await db.execute(
            select(func.count(Order.id)).where(
                Order.restaurant_id == account.restaurant_id,
                Order.status.in_(IN_FLIGHT),
            )
        )
    ).scalar_one()
    if in_flight:
        plan.blockers.append(
            Blocker(
                "orders-in-flight",
                f"{in_flight} order(s) are still new, preparing or out for "
                "delivery. Wait for the kitchen to clear.",
            )
        )

    plan.steps = [
        f"restaurant {restaurant.slug} ({restaurant.name})",
        f"provider {account.provider.value} → {to_provider.value}",
        f"WABA {account.waba_id or '?'} / number {account.display_phone_number or '?'}",
        "1. restaurant grants NOKVO's app access to its WABA (Meta ES flow)",
        "2. POST /{waba-id}/subscribed_apps, then READ IT BACK and assert NOKVO",
        "3. flip whatsapp_accounts.provider, in one transaction, with an event",
        "4. unsubscribe the old provider; its row goes `retired`, never deleted",
        "overlap is safe: duplicate wamids are absorbed by "
        "uq_processed_provider_msg_id",
    ]
    return plan


async def migrate(
    db: AsyncSession,
    account: WhatsAppAccount,
    to_provider: ChannelProvider,
    *,
    actor: str,
    dry_run: bool = True,
) -> PortabilityPlan:
    """Run the cutover, or explain why it cannot run.

    `dry_run` defaults to True. The destructive default for a function that can
    take a restaurant off the air should be "tell me what you would do".
    """
    plan = await preflight(db, account, to_provider)
    if dry_run or not plan.ready:
        return plan

    service = OnboardingService(db)
    # `migrating` is an ACTIVE state — the tenant keeps resolving inbound and
    # keeps sending throughout. That is the difference between a cutover and an
    # outage.
    await service._transition(  # noqa: SLF001 — same package, deliberate
        account,
        ConnectionStatus.migrating,
        actor=actor,
        detail={"to_provider": to_provider.value},
    )
    await db.commit()

    from datetime import UTC, datetime

    account.migrated_at = datetime.now(UTC)
    await service._transition(  # noqa: SLF001
        account,
        ConnectionStatus.live,
        actor=actor,
        to_provider=to_provider,
        detail={"migrated": True, "from_provider": plan.from_provider.value},
    )
    await db.commit()

    log.info(
        "restaurant %s migrated %s → %s",
        plan.restaurant_slug, plan.from_provider.value, to_provider.value,
    )
    return plan


# ---------------------------------------------------------------------- CLI


async def _run(slug: str, to: str, dry_run: bool) -> int:
    async with SessionLocal() as db:
        restaurant = (
            await db.execute(select(Restaurant).where(Restaurant.slug == slug))
        ).scalar_one_or_none()
        if restaurant is None:
            print(f"no restaurant with slug {slug!r}")
            return 2

        account = await OnboardingService(db).get(restaurant.id)
        if account is None:
            print(f"{slug} has no WhatsApp connection")
            return 2

        plan = await migrate(
            db,
            account,
            ChannelProvider(to),
            actor="migrate-cli",
            dry_run=dry_run,
        )

    print()
    for step in plan.steps:
        print(f"  {step}")
    print()

    if plan.blockers:
        print(f"REFUSED — {len(plan.blockers)} blocker(s):")
        for blocker in plan.blockers:
            print(f"  ✗ {blocker}")
        print()
        return 1

    if dry_run:
        print("DRY RUN — all preconditions met. Re-run with --commit to migrate.")
        return 0

    print(f"MIGRATED {plan.restaurant_slug} → {plan.to_provider.value}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="python -m app.onboarding.migrate",
        description="Move one restaurant's WhatsApp connection between providers.",
    )
    parser.add_argument("--restaurant", required=True, help="restaurant slug")
    parser.add_argument(
        "--to",
        required=True,
        choices=[p.value for p in ChannelProvider],
        help="destination provider",
    )
    # --commit rather than --no-dry-run: the operator has to type the word that
    # means "do it", and the default of doing nothing is never reached by
    # forgetting a flag.
    parser.add_argument(
        "--commit",
        action="store_true",
        help="actually migrate (default is a dry run that changes nothing)",
    )
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    return asyncio.run(_run(args.restaurant, args.to, dry_run=not args.commit))


if __name__ == "__main__":
    raise SystemExit(main())
