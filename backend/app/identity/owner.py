"""The restaurant's console account, created by the signup that connects them.

WHY THIS EXISTS AT ALL. Restaurant owners cannot sign in with a password
(README §40), so an owner's account can no longer be created by them. The only
moment NOKVO ever holds proof of who the owner is arrives during Embedded
Signup: they sign into their own Facebook account on the rep's laptop, and
`debug_token` names them. That is the moment the account has to be made, or
there will never be another one.

The id it stores is the same app-scoped id `app/identity/facebook.py` reads at
sign-in, because both go through NOKVO's one Meta app. That single fact is what
lets the owner walk away from the table and later sign in with the account they
already used, without anyone inventing a credential for them.

FOUR THINGS THIS REFUSES TO DO, all of them versions of "somebody else's
account got changed because a popup was completed":

  * it never touches a NOKVO staff account. If a rep finishes the popup with
    their OWN Facebook — because the owner walked off, or the laptop came back
    early — the rep must not be attached to the restaurant as its merchant;
  * it never moves an owner who already runs a different restaurant. That would
    silently strip the first restaurant of its only console account;
  * it never creates an account for a grant with no user behind it;
  * it never grants `superadmin`, which is `app/promote.py`'s alone.

Each of those returns an outcome rather than raising. A restaurant whose owner
account could not be made is still a connected, working restaurant — the rep
just has to be told, which is why `OnboardOut` carries this back to the screen.
"""

from __future__ import annotations

import enum
import logging
import secrets

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Restaurant, User, normalize_name

log = logging.getLogger("nokvo.identity.owner")


class OwnerOutcome(str, enum.Enum):
    """What happened to the owner's console account. Reported, never raised."""

    created = "created"
    attached = "attached"
    already = "already"
    # The refusals. Each leaves every existing row exactly as it was.
    runs_another = "runs_another"
    is_staff = "is_staff"
    no_user = "no_user"


#: Outcomes after which the owner can sign in and see this restaurant.
SIGNS_IN = frozenset({OwnerOutcome.created, OwnerOutcome.attached, OwnerOutcome.already})


def suggest_name(slug: str, *, suffixed: bool = False) -> str:
    """A console name for the restaurant's owner account.

    FROM THE RESTAURANT, NOT THE PERSON. Two reasons, and the second is the
    real one. Meta would tell us the owner's display name for the price of
    another Graph call, and it would be the wrong name anyway: a rep looking at
    `users` during a support call wants to see which restaurant an account
    belongs to, and restaurants outlive the individuals who sign them up.

    Slugs already satisfy the console's alphabet, so this only has to fit the
    32-character column and leave room for a suffix when the name is taken.
    """
    base = normalize_name(slug)[:27].strip("-.") or f"owner.{secrets.token_hex(4)}"
    return f"{base}.{secrets.token_hex(2)}" if suffixed else base


async def provision_owner(
    db: AsyncSession, restaurant: Restaurant, facebook_user_id: str
) -> tuple[OwnerOutcome, User | None]:
    """Give this restaurant's owner a console account. STAGES ROWS, NO COMMIT.

    The caller owns the transaction, exactly as `OnboardingService.attach`
    does, so the restaurant, its WhatsApp connection and its owner account all
    land together or not at all.
    """
    if not facebook_user_id:
        log.warning(
            "restaurant %s onboarded from a grant naming no Facebook user; "
            "no owner account created",
            restaurant.id,
        )
        return OwnerOutcome.no_user, None

    existing = (
        await db.execute(select(User).where(User.facebook_user_id == facebook_user_id))
    ).scalar_one_or_none()

    if existing is not None:
        if existing.is_superadmin:
            # Almost always the rep finishing their own popup by mistake.
            # Attaching them would make a NOKVO staff account into a merchant.
            log.warning(
                "restaurant %s was signed up with a NOKVO staff Facebook "
                "account (user %s); no owner account attached",
                restaurant.id,
                existing.id,
            )
            return OwnerOutcome.is_staff, existing

        if existing.restaurant_id == restaurant.id:
            return OwnerOutcome.already, existing

        if existing.restaurant_id is not None:
            log.warning(
                "facebook user behind restaurant %s already runs restaurant %s; "
                "not moving them",
                restaurant.id,
                existing.restaurant_id,
            )
            return OwnerOutcome.runs_another, existing

        existing.restaurant_id = restaurant.id
        await db.flush()
        return OwnerOutcome.attached, existing

    # Bounded: a slug is already unique, so a collision means a PREVIOUS owner
    # account for a restaurant of the same name. Rare, and one suffix settles
    # it — but the loop ends rather than trusting that.
    for attempt in range(5):
        candidate = suggest_name(restaurant.slug, suffixed=attempt > 0)
        user = User(
            name=candidate,
            password_hash=None,
            facebook_user_id=facebook_user_id,
            restaurant_id=restaurant.id,
        )
        try:
            # A SAVEPOINT, so a name collision does not poison the outer
            # transaction that is also holding a brand-new restaurant and its
            # WhatsApp connection. Without this the retry would roll back the
            # whole onboarding.
            async with db.begin_nested():
                db.add(user)
                await db.flush()
        except IntegrityError:
            continue

        log.info(
            "restaurant %s owner account created: %r (user %s)",
            restaurant.id,
            user.name,
            user.id,
        )
        return OwnerOutcome.created, user

    log.error("could not find a free console name for restaurant %s", restaurant.id)
    return OwnerOutcome.no_user, None
