"""The tier that decides who operates the platform.

⚠️ EVERY ROUTE HERE REFUSES A SUPERADMIN, AND THAT IS THE ENTIRE POINT OF THE
TIER. `require_superadmin` admits both roles because an ultraadmin can do
everything a superadmin can; `require_ultraadmin` admits only the higher one,
because the routes behind it decide who holds the lower one. A superadmin able
to mint superadmins would make the distinction decorative — and
`app/models/user.py` says outright that a tier "with nothing behind it is a lie
the type system tells".

⚠️ AND IT IS READ-MOSTLY BY DESIGN. There are exactly two writes: creating a
staff account and taking one away (plus opening an MFA window, which is how a
locked-out colleague gets back in). Everything a RESTAURANT needs done is done
through the superadmin console, so there is one code path per operation rather
than two that drift — and the drift is the dangerous part, because the second
copy is the one nobody tests.

⚠️ THE PANEL READS ACROSS EVERY TENANT, which is exactly what `tenancy.py`
forbids everywhere else. That is safe here for the reason `app/core/admin.py`
already sets out: the authorising axis is staff role rather than tenant
membership, and the two families are kept apart by construction — a router-level
dependency plus a test that walks the assembled app.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException, status
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import mfa
from app.core.admin import require_ultraadmin
from app.core.audit import record
from app.core.config import settings
from app.core.db import as_utc, get_session
from app.identity.google import is_org_address
from app.models import (
    AdminAuditEvent,
    Order,
    Restaurant,
    RestaurantDocument,
    Subscription,
    TermsAcceptance,
    User,
    UserRole,
)
from app.models.document import REQUIRED_KINDS
from app.models.plan import BY_CODE

log = logging.getLogger("nokvo.ultra")

SessionDep = Annotated[AsyncSession, Depends(get_session)]
UltraAdmin = Annotated[User, Depends(require_ultraadmin)]

router = APIRouter(
    prefix="/api/ultra",
    tags=["ultra"],
    # ⚠️ AT THE ROUTER LEVEL, so a route added later cannot forget it. Exactly
    # the arrangement `/api/admin` uses, and for the same reason: a convention
    # decays, a dependency does not.
    dependencies=[Depends(require_ultraadmin)],
)


# ----------------------------------------------------------------- the staff


class StaffOut(BaseModel):
    id: int
    name: str
    role: UserRole
    created_at: datetime
    #: Whether they hold a working second factor.
    mfa_enrolled: bool
    #: When their Google-alone window closes, if one is open. ⚠️ SHOWN because
    #: an open window is an account reduced to one credential, and that is
    #: something an ultraadmin should be able to see at a glance rather than
    #: discover.
    mfa_grace_ends_at: datetime | None = None
    recovery_codes_left: int = 0
    facebook_linked: bool = False
    #: README §74. Whether they have signed in with Google at least once.
    google_bound: bool = False
    google_email: str | None = None


class CreateStaffIn(BaseModel):
    """One field, because there is nothing else to ask for.

    README §76. NO `name` ANY MORE. An ultraadmin used to invent a username
    alongside the email; now the email IS the input and `derive_username`
    below picks one, the same way a superadmin's console name has never been
    something a restaurant owner gets to choose either.
    """

    #: The Workspace address this staff member will sign in with. Stored as a
    #: promise; the FIRST Google sign-in that matches it binds the subject —
    #: see `app/api/auth.py:_google_account_for`. Refused unless it sits on
    #: `settings.staff_email_domains` — see the route.
    google_email: str = Field(min_length=3, max_length=320)


class CreatedStaffOut(BaseModel):
    staff: StaffOut
    #: Nothing further to hand over. Google IS the credential now — there is
    #: no temporary password to relay the way there used to be.
    mfa_grace_ends_at: datetime


class ReprovisionIn(BaseModel):
    """A new address for an existing account. Same shape as `CreateStaffIn`."""

    google_email: str = Field(min_length=3, max_length=320)


class GraceIn(BaseModel):
    days: int = Field(default=mfa.DEFAULT_GRACE_DAYS, ge=1, le=30)


class UltraConfigOut(BaseModel):
    """What the console form needs to validate an address before submitting.

    README §76. Served rather than hard-coded in the frontend for the same
    reason `GoogleConfig` and `FacebookConfig` are: the allowed domains are a
    backend deploy, not a frontend rebuild.
    """

    staff_email_domains: list[str]


async def _staff_out(db: AsyncSession, user: User) -> StaffOut:
    from app.models import RecoveryCode

    enrolled = await mfa.is_enrolled(db, user)
    left = 0
    if enrolled:
        left = int(
            await db.scalar(
                select(func.count(RecoveryCode.id)).where(
                    RecoveryCode.user_id == user.id,
                    RecoveryCode.used_at.is_(None),
                )
            )
            or 0
        )
    return StaffOut(
        id=user.id,
        name=user.name,
        role=user.role,
        created_at=as_utc(user.created_at),
        mfa_enrolled=enrolled,
        mfa_grace_ends_at=as_utc(user.mfa_grace_ends_at),
        recovery_codes_left=left,
        facebook_linked=user.facebook_linked,
        google_bound=user.google_bound,
        google_email=user.google_email,
    )


@router.get("/staff", response_model=list[StaffOut])
async def staff(db: SessionDep) -> list[StaffOut]:
    """Everyone who can operate the platform, and whether they are protected."""
    users = (
        (
            await db.execute(
                select(User)
                .where(User.role.in_((UserRole.superadmin, UserRole.ultraadmin)))
                .order_by(User.id)
            )
        )
        .scalars()
        .all()
    )
    return [await _staff_out(db, u) for u in users]


async def derive_username(db: AsyncSession, email: str) -> str:
    """A console name for `email`, guaranteed free. Nobody types this any more.

    README §76. THE LOCAL PART, CLEANED AND MADE UNIQUE. Lower-cased and
    stripped to `NAME_PATTERN`'s alphabet, since a Workspace local part can
    carry a `+` or characters a console name must not; suffixed `-2`, `-3`...
    on collision. `python -m app.promote --create` imports this too, so there
    is exactly one rule for what a derived name looks like — the same reason
    `app/identity/google.py:is_org_address` is one function two callers share
    rather than two copies that drift.
    """
    local, _, _ = email.strip().lower().partition("@")
    cleaned = "".join(ch for ch in local if ch.isalnum() or ch in "._-").strip("._-")
    base = (cleaned or "staff")[:32]

    candidate = base
    suffix = 2
    while True:
        taken = await db.scalar(select(User.id).where(User.name == candidate))
        if taken is None:
            return candidate
        tail = f"-{suffix}"
        candidate = f"{base[: 32 - len(tail)]}{tail}"
        suffix += 1


def _validated_email(address: str) -> str:
    """The one place `CreateStaffIn`/`ReprovisionIn` both check their address.

    README §76. Refuses a malformed address AND one off
    `settings.staff_email_domains` — this is the moment privilege is granted,
    so it is the moment that must fail closed, the same reasoning
    `_google_account_for` (`app/api/auth.py`) applies at bind time.
    """
    address = address.strip().lower()
    if "@" not in address or address.startswith("@") or address.endswith("@"):
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            "That doesn't look like an email address.",
        )
    if not is_org_address(address):
        domains = ", ".join(settings.staff_email_domains) or "none configured"
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"That address isn't on an allowed domain ({domains}).",
        )
    return address


@router.get("/config", response_model=UltraConfigOut)
async def ultra_config() -> UltraConfigOut:
    return UltraConfigOut(staff_email_domains=list(settings.staff_email_domains))


@router.post(
    "/staff", response_model=CreatedStaffOut, status_code=status.HTTP_201_CREATED
)
async def create_staff(
    body: CreateStaffIn, db: SessionDep, actor: UltraAdmin
) -> CreatedStaffOut:
    """Mint a superadmin, provisioned for Google sign-in. No password.

    ⚠️ SUPERADMIN, NEVER ULTRAADMIN. This route cannot create its own tier. A
    tier that can replicate itself through an HTTP call is one compromised
    session away from being permanent — and the one place that CAN mint an
    ultraadmin is `python -m app.promote --ultraadmin`, which needs database
    access and therefore a person who already holds everything.

    ⚠️ README §76. NO PASSWORD ANYWHERE, AND NO USERNAME TO TYPE EITHER. An
    ultraadmin provisions an address; `derive_username` picks the name, the
    FIRST Google sign-in that matches the address binds the subject
    (`app/api/auth.py:_google_account_for`), and there is nothing to relay,
    generate, or leak in transit.
    """
    address = _validated_email(body.google_email)
    name = await derive_username(db, address)

    user = User(
        name=name,
        role=UserRole.superadmin,
        restaurant_id=None,
        google_email=address,
    )
    # ⚠️ A WINDOW, OR THEY CANNOT GET IN AT ALL. Enforcement requires a second
    # factor; enrolling one requires a session; getting a session requires the
    # second factor. Somebody has to break that circle, and creation is the only
    # moment where doing so is obviously safe — the account has never been used.
    ends = await mfa.grant_grace(db, user, days=mfa.DEFAULT_GRACE_DAYS)

    db.add(user)
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"An account named {name!r} already exists, or {address!r} is "
            "already provisioned for a different one.",
        ) from None

    record(
        db,
        actor=actor,
        action="staff.created",
        target_type="user",
        target_id=user.id,
        detail={"name": user.name, "role": user.role.value, "google_email": address},
    )
    await db.commit()
    await db.refresh(user)

    log.warning("staff account %s created by ultraadmin:%s", user.name, actor.id)
    return CreatedStaffOut(
        staff=await _staff_out(db, user),
        mfa_grace_ends_at=ends,
    )


@router.post("/staff/{user_id}/disable", response_model=StaffOut)
async def disable_staff(
    user_id: int, db: SessionDep, actor: UltraAdmin
) -> StaffOut:
    """Take away staff access.

    ⚠️ DEMOTED, NOT DELETED, AND THE DIFFERENCE IS THE AUDIT TRAIL. Deleting the
    row would set `admin_audit_log.actor_user_id` to NULL on everything they
    ever did — `app/models/audit.py` keeps `actor_name` precisely so the record
    survives, but the link is worth keeping too. An owner-role account with no
    restaurant cannot sign in at all (`_google_account_for` refuses non-staff),
    so demotion IS revocation; it just leaves the history intact.
    """
    if user_id == actor.id:
        # ⚠️ NOT PATERNALISM — A LOCKOUT. An ultraadmin demoting themselves loses
        # the tier that would let them undo it, and the only repair is
        # `python -m app.promote` from a machine with database credentials.
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "You cannot disable your own account. Ask another UltraAdmin.",
        )

    user = await db.get(User, user_id)
    if user is None or user.role is UserRole.owner:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such staff account.")

    was = user.role
    user.role = UserRole.owner
    record(
        db,
        actor=actor,
        action="staff.disabled",
        target_type="user",
        target_id=user.id,
        detail={"name": user.name, "was": was.value},
    )
    await db.commit()
    await db.refresh(user)

    log.warning(
        "staff account %s disabled by ultraadmin:%s (was %s)",
        user.name, actor.id, was.value,
    )
    return await _staff_out(db, user)


@router.post("/staff/{user_id}/email", response_model=StaffOut)
async def reprovision_staff(
    user_id: int, body: ReprovisionIn, db: SessionDep, actor: UltraAdmin
) -> StaffOut:
    """Re-point a staff account at a new Google address.

    README §76. THE REPAIR THAT DID NOT EXIST BEFORE THIS FILE HAD TO HAVE
    ONE. With no password anywhere, a staff member whose Workspace address
    changed — a rename, an offboarded-and-reissued account — had no console
    repair at all, only `python -m app.promote --google-email` from a machine
    holding database credentials. This is that command's console equivalent.

    ⚠️ CLEARS THE BOUND SUBJECT, same as `promote.py`'s `--google-email`. The
    NEXT Google sign-in that matches the new address is what rebinds
    (`app/api/auth.py:_google_account_for`) — never this route itself, which
    only makes the promise.
    """
    user = await db.get(User, user_id)
    if user is None or not user.is_superadmin:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such staff account.")

    address = _validated_email(body.google_email)
    was = user.google_email
    user.google_email = address
    user.google_sub = None
    try:
        await db.flush()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"{address!r} is already provisioned for a different account.",
        ) from None

    record(
        db,
        actor=actor,
        action="staff.reprovisioned",
        target_type="user",
        target_id=user.id,
        detail={"name": user.name, "was": was, "google_email": address},
    )
    await db.commit()
    await db.refresh(user)

    log.warning(
        "staff account %s reprovisioned by ultraadmin:%s (was %s)",
        user.name, actor.id, was,
    )
    return await _staff_out(db, user)


@router.post("/staff/{user_id}/grace", response_model=StaffOut)
async def open_window(
    user_id: int, body: GraceIn, db: SessionDep, actor: UltraAdmin
) -> StaffOut:
    """Let a locked-out colleague sign in with Google alone while they re-enrol.

    ⚠️ THIS REDUCES SOMEBODY'S ACCOUNT TO ONE FACTOR FOR THE LENGTH OF THE
    WINDOW. It is the repair for a lost phone, and it is deliberately a thing a
    named person does on purpose, to one named account, for a stated number of
    days — never a default and never a global setting.
    """
    user = await db.get(User, user_id)
    if user is None or not mfa.requires_mfa(user):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such staff account.")

    if await mfa.is_enrolled(db, user):
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"{user.name} already has a working second factor, so a window "
            f"would be ignored. Revoke it first if they have lost their phone.",
        )

    ends = await mfa.grant_grace(db, user, days=body.days)
    record(
        db,
        actor=actor,
        action="staff.grace_granted",
        target_type="user",
        target_id=user.id,
        detail={"name": user.name, "days": body.days, "until": ends.isoformat()},
    )
    await db.commit()
    await db.refresh(user)
    return await _staff_out(db, user)


# ----------------------------------------------------------- the restaurants


class TenantRow(BaseModel):
    """One restaurant, as an ultraadmin needs to see it in a list."""

    id: int
    slug: str
    name: str
    accepts_orders: bool
    #: The commercial relationship, at a glance.
    plan_code: str | None = None
    subscription_status: str | None = None
    charges_collected: int = 0
    #: ⚠️ THE TWO COMPLIANCE FACTS THAT DECIDE WHETHER THIS RESTAURANT SHOULD BE
    #: TRADING AT ALL, on the row rather than a click away — a list that hides
    #: them is a list nobody uses to find the problem.
    documents_verified: bool = False
    terms_accepted: bool = False
    orders_30d: int = 0


@router.get("/restaurants", response_model=list[TenantRow])
async def tenants(db: SessionDep) -> list[TenantRow]:
    """Every restaurant, with the facts that decide whether it should be live.

    ⚠️ AGGREGATED IN SQL, NOT IN A LOOP. This is the page an ultraadmin opens
    during an incident; one query per restaurant would make it the slowest
    screen in the product exactly when somebody needs it fastest.
    """
    restaurants = (
        (await db.execute(select(Restaurant).order_by(Restaurant.id))).scalars().all()
    )
    if not restaurants:
        return []

    ids = [r.id for r in restaurants]

    subs = {
        s.restaurant_id: s
        for s in (
            await db.execute(
                select(Subscription).where(Subscription.restaurant_id.in_(ids))
            )
        )
        .scalars()
        .all()
    }

    verified: dict[int, int] = {}
    for restaurant_id, count in await db.execute(
        select(
            RestaurantDocument.restaurant_id, func.count(RestaurantDocument.id)
        )
        .where(
            RestaurantDocument.restaurant_id.in_(ids),
            RestaurantDocument.kind.in_(REQUIRED_KINDS),
            RestaurantDocument.verified_at.is_not(None),
        )
        .group_by(RestaurantDocument.restaurant_id)
    ):
        verified[restaurant_id] = count

    accepted = {
        row
        for row in (
            await db.execute(
                select(TermsAcceptance.restaurant_id).where(
                    TermsAcceptance.restaurant_id.in_(ids),
                    TermsAcceptance.accepted_at.is_not(None),
                )
            )
        ).scalars()
    }

    from datetime import timedelta

    since = datetime.now(UTC) - timedelta(days=30)
    orders: dict[int, int] = {}
    for restaurant_id, count in await db.execute(
        select(Order.restaurant_id, func.count(Order.id))
        .where(Order.restaurant_id.in_(ids), Order.created_at >= since)
        .group_by(Order.restaurant_id)
    ):
        orders[restaurant_id] = count

    rows = []
    for r in restaurants:
        sub = subs.get(r.id)
        rows.append(
            TenantRow(
                id=r.id,
                slug=r.slug,
                name=r.name,
                accepts_orders=r.accepts_orders,
                plan_code=sub.plan_code if sub else None,
                subscription_status=sub.status.value if sub else None,
                charges_collected=sub.charges_collected if sub else 0,
                # Both required kinds, both ticked by a human. Anything less is
                # not verified, and rounding up here would be the whole control
                # quietly failing open.
                documents_verified=verified.get(r.id, 0) >= len(REQUIRED_KINDS),
                terms_accepted=r.id in accepted,
                orders_30d=orders.get(r.id, 0),
            )
        )
    return rows


# ------------------------------------------------------------------- the log


class AuditRow(BaseModel):
    id: int
    actor_name: str
    action: str
    target_type: str
    target_id: int | None
    detail: dict | None
    created_at: datetime


@router.get("/audit", response_model=list[AuditRow])
async def audit(
    db: SessionDep, limit: int = 100, action: str | None = None
) -> list[AuditRow]:
    """What every staff member has done, including other superadmins.

    ⚠️ THE CROSS-STAFF VIEW IS ONE OF THE THREE THINGS THAT MAKE THIS TIER REAL.
    A superadmin can see the log for a restaurant they are working on; only an
    ultraadmin can read what OTHER STAFF did, which is the difference between
    operating the platform and overseeing who operates it.
    """
    query = select(AdminAuditEvent).order_by(AdminAuditEvent.id.desc())
    if action:
        query = query.where(AdminAuditEvent.action == action)

    rows = (await db.execute(query.limit(min(limit, 500)))).scalars().all()
    return [
        AuditRow(
            id=r.id,
            actor_name=r.actor_name,
            action=r.action,
            target_type=r.target_type,
            target_id=r.target_id,
            detail=r.detail,
            created_at=as_utc(r.created_at),
        )
        for r in rows
    ]


@router.get("/plans")
async def plans() -> list[dict]:
    """The plan table as this deployment understands it."""
    return [
        {
            "code": p.code,
            "months": p.months,
            "label": p.label,
            "unlock": p.unlock,
            "perks": list(p.perks),
            "priority": p.priority,
            "monthly_paise": p.monthly_paise,
            "contract_paise": p.contract_paise,
        }
        for p in BY_CODE.values()
    ]
