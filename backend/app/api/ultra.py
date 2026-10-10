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
from datetime import UTC, date, datetime, timedelta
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
    BILLED_CATEGORIES,
    AdminAuditEvent,
    MessageCategory,
    MessageUsage,
    Order,
    Restaurant,
    RestaurantDocument,
    Subscription,
    TermsAcceptance,
    User,
    UserRole,
)
from app.models.document import REQUIRED_KINDS
from app.models.inbound import InboundMessage
from app.schemas.admin import required_document_kinds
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
        required = required_document_kinds(r.business_type)
        rows.append(
            TenantRow(
                id=r.id,
                slug=r.slug,
                name=r.name,
                accepts_orders=r.accepts_orders,
                plan_code=sub.plan_code if sub else None,
                subscription_status=sub.status.value if sub else None,
                charges_collected=sub.charges_collected if sub else 0,
                # Required kinds for this business type, ticked by a human.
                documents_verified=verified.get(r.id, 0) >= len(required),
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


# ------------------------------------------------------- the message tracker


#: What the tab offers, and the cap. 90 days rather than "all time" because the
#: table has one row per outbound message and an unbounded default is the kind
#: of query that is fine for a year and then is not.
MAX_DAYS = 90


class CategoryTotal(BaseModel):
    """One of Meta's four categories, counted."""

    category: str
    messages: int
    #: ⚠️ NOT DERIVABLE FROM `messages`, AND THAT IS THE POINT. Service
    #: conversations are free and free entry points exist, so "sent" and "paid
    #: for" are different numbers — a tab showing only the first cannot be
    #: reconciled against an invoice. See `app/models/message_usage.py`.
    billable: int
    failed: int


class DailyTotal(BaseModel):
    """One day, split four ways. The shape a stacked bar wants."""

    day: date
    service: int = 0
    marketing: int = 0
    utility: int = 0
    authentication: int = 0
    unknown: int = 0


class TenantMessages(BaseModel):
    """One restaurant's split, or NOKVO's own.

    `restaurant_id` is null for messages sent from the platform number, which
    belongs to no tenant by definition (`app/channels/routing.py`). Those are
    real messages on a real invoice — mostly sign-in codes — so they get a row
    rather than being dropped.
    """

    restaurant_id: int | None = None
    name: str
    slug: str | None = None
    service: int = 0
    marketing: int = 0
    utility: int = 0
    authentication: int = 0
    unknown: int = 0
    total: int = 0
    billable: int = 0


class MessagesOut(BaseModel):
    days: int
    since: datetime
    #: Every message counted here, across every tenant.
    total: int
    billable: int
    totals: list[CategoryTotal]
    daily: list[DailyTotal]
    by_restaurant: list[TenantMessages]
    #: ⚠️ SURFACED RATHER THAN SWALLOWED. Messages whose status carried no
    #: `pricing` block from the provider. A number that climbs here means the
    #: tracker is going blind — see `MessageCategory.unknown`.
    unclassified: int


def _bucket(category) -> str:
    """Which column a stored category counts into.

    ⚠️ FALLS BACK TO `unknown` RATHER THAN RAISING. The column is a plain
    VARCHAR with no CHECK behind it (see the migration), so a value written by
    anything other than `category_of` — a hand-fixed row, a future category
    restored from a backup — would otherwise `setattr` a field that does not
    exist and 500 this page. This is the panel somebody opens during an
    incident; it must not be the second thing broken.
    """
    value = category.value if isinstance(category, MessageCategory) else str(category)
    return value if value in DailyTotal.model_fields else MessageCategory.unknown.value


@router.get("/messages", response_model=MessagesOut)
async def messages(db: SessionDep, days: int = 30) -> MessagesOut:
    """WhatsApp messages by Meta's own category, across every restaurant.

    ⚠️ THIS COUNTS WHAT META SAYS IT BILLED US FOR, not what we think we sent.
    `app/models/message_usage.py` sets out why those are different claims and
    why only the first one is worth putting on a page.

    ⚠️ THREE AGGREGATES IN SQL, NOT ONE SCAN IN PYTHON — the same rule
    `tenants` above states. This is a whole-platform table with one row per
    outbound message; pulling it into the process to count it in a loop would
    work in testing and fall over at exactly the volume that makes the page
    worth having.
    """
    days = max(1, min(days, MAX_DAYS))
    since = datetime.now(UTC) - timedelta(days=days)

    # ------------------------------------------------------------ by category
    totals: dict[str, CategoryTotal] = {
        c.value: CategoryTotal(category=c.value, messages=0, billable=0, failed=0)
        for c in MessageCategory
    }
    for category, count, billable, failed in await db.execute(
        select(
            MessageUsage.category,
            func.count(MessageUsage.id),
            func.count(MessageUsage.id).filter(MessageUsage.billable.is_(True)),
            func.count(MessageUsage.id).filter(MessageUsage.status == "failed"),
        )
        .where(MessageUsage.occurred_at >= since)
        .group_by(MessageUsage.category)
    ):
        # ⚠️ ADDED, NOT ASSIGNED. `_bucket` can fold two stored values into one
        # column — anything it does not recognise becomes `unknown` — so a
        # straight assignment would silently keep whichever group SQL returned
        # last and drop the other.
        into = totals[_bucket(category)]
        into.messages += int(count)
        into.billable += int(billable)
        into.failed += int(failed)

    # ---------------------------------------------------------------- by day
    #
    # `func.date` rather than `date_trunc`: this has to answer identically on
    # Postgres in production and on SQLite under test, and the suite is the only
    # thing that ever proves the query is right.
    #
    # ⚠️ THE DAY BOUNDARY IS UTC, DELIBERATELY. `occurred_at` is Meta's own
    # timestamp and Meta bills on UTC days, so a tally cut at midnight IST would
    # never line up with an invoice — which is the one thing this page exists to
    # be checked against. The console renders each `day` in the reader's own
    # timezone, which is a label, not a boundary.
    daily: dict[date, DailyTotal] = {}
    for day_value, category, count in await db.execute(
        select(
            func.date(MessageUsage.occurred_at).label("day"),
            MessageUsage.category,
            func.count(MessageUsage.id),
        )
        .where(MessageUsage.occurred_at >= since)
        .group_by("day", MessageUsage.category)
    ):
        day = day_value if isinstance(day_value, date) else date.fromisoformat(
            str(day_value)[:10]
        )
        row = daily.setdefault(day, DailyTotal(day=day))
        key = _bucket(category)
        setattr(row, key, getattr(row, key) + int(count))

    # --------------------------------------------------------- by restaurant
    names = {
        r.id: r
        for r in (await db.execute(select(Restaurant))).scalars().all()
    }
    by_restaurant: dict[int | None, TenantMessages] = {}
    for restaurant_id, category, count, billable in await db.execute(
        select(
            MessageUsage.restaurant_id,
            MessageUsage.category,
            func.count(MessageUsage.id),
            func.count(MessageUsage.id).filter(MessageUsage.billable.is_(True)),
        )
        .where(MessageUsage.occurred_at >= since)
        .group_by(MessageUsage.restaurant_id, MessageUsage.category)
    ):
        restaurant = names.get(restaurant_id)
        row = by_restaurant.setdefault(
            restaurant_id,
            TenantMessages(
                restaurant_id=restaurant_id,
                # A deleted restaurant leaves its rows behind with a null link
                # (ON DELETE SET NULL), so "NOKVO" is not the only reason for a
                # null and the label must not claim it is.
                # A null id is NOKVO's own number. The numbered fallback is
                # unreachable while the foreign key holds — a deleted
                # restaurant nulls the link rather than leaving it dangling —
                # and is here so a row can never be dropped from a total for
                # want of a name.
                name=restaurant.name if restaurant else (
                    "NOKVO platform number" if restaurant_id is None else
                    f"Restaurant #{restaurant_id}"
                ),
                slug=restaurant.slug if restaurant else None,
            ),
        )
        key = _bucket(category)
        setattr(row, key, getattr(row, key) + int(count))
        row.total += int(count)
        row.billable += int(billable)

    ordered = [totals[c.value] for c in BILLED_CATEGORIES]
    unclassified = totals[MessageCategory.unknown.value].messages

    return MessagesOut(
        days=days,
        since=since,
        total=sum(t.messages for t in totals.values()),
        billable=sum(t.billable for t in totals.values()),
        totals=ordered,
        daily=[daily[d] for d in sorted(daily)],
        by_restaurant=sorted(
            by_restaurant.values(), key=lambda r: r.total, reverse=True
        ),
        unclassified=unclassified,
    )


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


# ------------------------------------------------------------ voice ordering


class ReasonTotal(BaseModel):
    reason: str
    count: int


class VoiceDay(BaseModel):
    day: date
    transcribed: int = 0
    refused: int = 0


class QueueHealth(BaseModel):
    """The durable inbox itself, across every kind — not only voice.

    ⚠️ WIDER THAN THE TAB IT SITS ON, DELIBERATELY. Voice is what required
    `INBOUND_QUEUE_ENABLED`, so voice is what put every inbound message on this
    table; a parking lot nobody can see is the cost of that, and it would be
    perverse to surface it for audio alone.
    """

    #: Terminal, undecidable, and waiting for a human. `messaging/inbox.py`
    #: parks a row here when it cannot tell whether a mutation happened.
    needs_review: int
    #: Not yet processed. A number that does not fall is a stalled worker.
    pending: int
    #: Age in seconds of the oldest unprocessed row, or None when there is none.
    oldest_pending_seconds: float | None
    #: Median seconds from arrival to completion in the window. This is what
    #: `drain_once` walking partitions serially actually costs everyone else.
    median_lag_seconds: float | None


class VoiceOut(BaseModel):
    days: int
    since: datetime
    #: ⚠️ WHETHER THE FEATURE IS ON, SHOWN BESIDE THE NUMBERS. Zero voice notes
    #: has two completely different meanings depending on this, and a tracker
    #: that cannot tell them apart invites "voice is broken" when the answer is
    #: "voice is switched off".
    enabled: bool
    configured: bool
    received: int
    transcribed: int
    refused: int
    #: Still in flight: enqueued, not yet terminal.
    in_flight: int
    #: What Deepgram is billed on. Seconds are summed and shown as minutes
    #: because that is the unit on the invoice.
    audio_minutes: float
    reasons: list[ReasonTotal]
    daily: list[VoiceDay]
    queue: QueueHealth


#: Terminal states. A row outside these is still in flight.
_ENDED = ("done", "needs_review")


@router.get("/voice", response_model=VoiceOut)
async def voice(db: SessionDep, days: int = 30) -> VoiceOut:
    """Voice notes: how many, how they ended, and what the audio cost.

    ⚠️ IT COUNTS ROWS, NOT TRANSCRIPTS. `inbound_messages` keeps its metadata
    after `payload_encrypted` is erased, which is the only reason this page can
    exist at all — nothing here has ever held what a diner said.

    ⚠️ `kind IS NULL` IS NOT "NOT A VOICE NOTE". Every row enqueued before
    migration `f2a7c41d9b06` has a null kind, so the filter is `kind = 'audio'`
    and a window reaching back past that deploy under-counts rather than
    mis-counts. The alternative — treating null as text — would be a number that
    looks right and is wrong.

    ⚠️ A REFUSAL IS A NON-NULL `error` ON A FINISHED ROW. `_process` clears the
    error when the pipeline succeeds precisely so a retried-then-successful
    voice note does not read as a failure here.
    """
    days = max(1, min(days, MAX_DAYS))
    since = datetime.now(UTC) - timedelta(days=days)
    audio = InboundMessage.kind == "audio"
    window = InboundMessage.created_at >= since

    received, transcribed, refused, in_flight, seconds = (
        await db.execute(
            select(
                func.count(InboundMessage.id),
                func.count(InboundMessage.id).filter(
                    InboundMessage.status.in_(_ENDED),
                    InboundMessage.error.is_(None),
                ),
                func.count(InboundMessage.id).filter(
                    InboundMessage.status.in_(_ENDED),
                    InboundMessage.error.is_not(None),
                ),
                func.count(InboundMessage.id).filter(
                    InboundMessage.status.not_in(_ENDED)
                ),
                func.coalesce(func.sum(InboundMessage.audio_seconds), 0.0),
            ).where(audio, window)
        )
    ).one()

    # ------------------------------------------------------- why they failed
    reasons = [
        ReasonTotal(reason=str(reason), count=int(count))
        for reason, count in await db.execute(
            select(InboundMessage.error, func.count(InboundMessage.id))
            .where(audio, window, InboundMessage.error.is_not(None))
            .group_by(InboundMessage.error)
            .order_by(func.count(InboundMessage.id).desc())
        )
    ]

    # ------------------------------------------------------------- by day
    #
    # `func.date`, not `date_trunc`, so this answers identically on Postgres in
    # production and on SQLite under test — the same rule `/messages` states.
    daily: dict[date, VoiceDay] = {}
    for day_value, ended, failed in await db.execute(
        select(
            func.date(InboundMessage.created_at).label("day"),
            func.count(InboundMessage.id).filter(InboundMessage.status.in_(_ENDED)),
            func.count(InboundMessage.id).filter(
                InboundMessage.status.in_(_ENDED), InboundMessage.error.is_not(None)
            ),
        )
        .where(audio, window)
        .group_by("day")
    ):
        day = (
            day_value
            if isinstance(day_value, date)
            else date.fromisoformat(str(day_value)[:10])
        )
        daily[day] = VoiceDay(
            day=day, transcribed=int(ended) - int(failed), refused=int(failed)
        )

    return VoiceOut(
        days=days,
        since=since,
        enabled=settings.voice_ordering_enabled,
        configured=bool(settings.deepgram_api_key),
        received=int(received),
        transcribed=int(transcribed),
        refused=int(refused),
        in_flight=int(in_flight),
        audio_minutes=round(float(seconds or 0) / 60, 2),
        reasons=reasons,
        daily=[daily[d] for d in sorted(daily)],
        queue=await _queue_health(db, since),
    )


async def _queue_health(db, since: datetime) -> QueueHealth:
    """The inbox's own state. Counts are LIVE, lag is over the window.

    ⚠️ `needs_review` AND `pending` ARE NOT WINDOWED, and that is the point. A
    row parked three weeks ago is still parked; hiding it because it is old is
    how the parking lot became invisible in the first place.
    """
    needs_review, pending, oldest = (
        await db.execute(
            select(
                func.count(InboundMessage.id).filter(
                    InboundMessage.status == "needs_review"
                ),
                func.count(InboundMessage.id).filter(
                    InboundMessage.status.in_(("pending", "processing"))
                ),
                func.min(InboundMessage.created_at).filter(
                    InboundMessage.status.in_(("pending", "processing"))
                ),
            )
        )
    ).one()

    # ⚠️ A MEDIAN IN PYTHON, NOT `percentile_cont` IN SQL. The suite runs on
    # SQLite, which has no ordered-set aggregate, and a number that is only
    # ever exercised in production is a number nobody can trust. The row count
    # is bounded by the window and by `completed_at IS NOT NULL`.
    lags = [
        (as_utc(done) - as_utc(made)).total_seconds()
        for made, done in await db.execute(
            select(InboundMessage.created_at, InboundMessage.completed_at).where(
                InboundMessage.created_at >= since,
                InboundMessage.completed_at.is_not(None),
            )
        )
    ]
    lags.sort()

    return QueueHealth(
        needs_review=int(needs_review),
        pending=int(pending),
        oldest_pending_seconds=(
            (datetime.now(UTC) - as_utc(oldest)).total_seconds() if oldest else None
        ),
        median_lag_seconds=round(lags[len(lags) // 2], 2) if lags else None,
    )


# ------------------------------------------------- what NOKVO owes restaurants
#
# ⚠️ ON THE ULTRA SURFACE, NOT THE RESTAURANT CONSOLE. This is NOKVO's payable.
# A restaurant seeing "you are owed ₹4,200" invites a conversation about when,
# which is a support load NOKVO should carry by paying rather than by explaining.
#
# ⚠️ AND IT IS A STOPGAP. It exists only while `DINER_PAYMENTS_SPLIT_ENABLED` is
# false — Easy Split is not enabled on the production merchant account. With it
# true, Cashfree allocates the share and this report is permanently empty, which
# is the point: the day it is switched on, nothing here needs removing.


class SettlementModeRow(BaseModel):
    """One fulfilment mode's share of a restaurant's balance (§212).

    ⚠️ **ORDERS AND FEE ARE NOT PROPORTIONAL, AND DINE-IN IS WHY.** §190 charges
    the ₹5 ONCE PER SITTING, so a table that had starters, mains and dessert is
    three rows here and ₹5 of fee — `test_a_second_round_is_charged_no_fee`
    asserts the second round carries zero. Reading this as "orders × the rate"
    would over-deduct a busy dining room several times a night, which is exactly
    why `settlements._FEE` sums the order's own frozen charge instead.
    """

    #: `FulfilmentMode`'s own value — "delivery", "takeaway", "dine_in".
    mode: str
    orders: int
    gross_paise: int
    fee_paise: int
    owed_paise: int


class SettlementRow(BaseModel):
    restaurant_id: int
    restaurant_name: str
    orders: int
    #: What the diners paid, before NOKVO's cut. Not what to transfer.
    gross_paise: int
    #: NOKVO's charge across those orders, summed from the rows — never a rate
    #: times a count. See `SettlementModeRow`.
    fee_paise: int
    #: `gross_paise - fee_paise`. THE ONE FIGURE THAT GOES INTO A BANK.
    owed_paise: int
    oldest_paid_at: datetime | None

    # -------------------------------------------- who actually bore the fee
    #
    # ⚠️ **SPLIT FROM THE ORDERS, NOT FROM THE RESTAURANT'S SWITCH (§218).**
    # `orders.fee_borne_by_restaurant` is frozen at placement, so one batch can
    # legitimately hold both kinds — an owner who flipped the switch mid-week.
    # Reading the restaurant's current flag would relabel orders that were
    # already settled under the other arrangement.
    #
    # ⚠️ AND THEY SUM TO `fee_paise`, which is what makes them checkable rather
    # than a second opinion about the same number.

    #: The part of `fee_paise` the KITCHEN absorbed. The diner was charged
    #: nothing for it, so it never entered `gross_paise` — this comes out of the
    #: kitchen's own takings, and it is the figure an owner rings up about.
    fee_borne_paise: int = 0
    #: The part the DINER paid. It IS inside `gross_paise`: NOKVO collected it
    #: on its own behalf and is keeping it, and the kitchen's revenue is
    #: untouched.
    fee_from_diner_paise: int = 0

    # ------------------------------------------------- where the money goes
    #
    # ⚠️ **THE ACCOUNT TRAVELS WITH THE AMOUNT (§218).** Whoever reads this is
    # about to make a transfer; an amount with no account means a second screen
    # per restaurant, matched by name, which is how money reaches the wrong
    # kitchen.
    #
    # ⚠️ **AND THE FULL NUMBER IS HERE, WHICH `RestaurantDetail` DELIBERATELY
    # REFUSES.** That schema says "a full account number has no reason to leave
    # the database — the console shows who it belongs to and which branch, which
    # is enough to RECOGNISE the right account". Recognising is all that surface
    # needs. This one exists to make a payment, and a masked number cannot be
    # typed into a bank — it would send the reader to the database anyway, which
    # is worse than this.
    #
    # The exposure is narrower than it looks: every route on this router is
    # `require_ultraadmin`, the role that can create and disable superadmins. It
    # must not be widened to the superadmin surfaces.
    bank_account_holder: str | None = None
    bank_account_number: str | None = None
    bank_ifsc: str | None = None
    #: The same totals split by how the food was handed over. Sums to the
    #: figures above, which is what makes it checkable rather than decorative.
    by_mode: list[SettlementModeRow] = []


class SettlementOrderRow(BaseModel):
    """One line of the ledger, with its subtraction shown rather than applied.

    ⚠️ **ALL THREE FIGURES, BECAUSE A LEDGER IS CHECKED AND NOT TRUSTED.** This
    used to carry `share_paise` alone, which is the only number needed to make
    a transfer and the wrong number to reconcile one: a restaurant querying a
    payment asks about the order total they can see, and nobody could tie the
    two together without opening a database.
    """

    code: str
    paid_at: datetime | None
    #: How the food was handed over — `FulfilmentMode`'s own value.
    #:
    #: ⚠️ **ADDED BY §212 BECAUSE A ₹0 FEE LOOKS LIKE A BUG WITHOUT IT.** Zero is
    #: correct on a second dine-in round (§190 charges once a sitting) and wrong
    #: on a delivery, and nothing on this screen could tell those apart.
    mode: str = "delivery"
    #: What the diner paid for this order.
    total_paise: int
    #: NOKVO's charge on it — normally ₹7.50, read off the order and never
    #: assumed. See `settlements._FEE`: an order that carried a different
    #: charge, or none, must show what it actually took.
    fee_paise: int
    #: The restaurant's share, not the order total — what to transfer.
    share_paise: int


class SettleIn(BaseModel):
    #: The order codes one bank transfer covered.
    #:
    #: ⚠️ NAMED, NEVER "EVERYTHING OWED". Settling by outstanding balance would
    #: absorb an order paid between reading the report and pressing the button:
    #: money marked as sent that nobody sent.
    codes: list[str] = Field(min_length=1, max_length=500)


class SettleOut(BaseModel):
    settled: int
    settled_paise: int
    #: Codes that were not owed — already settled, refunded, or never accepted.
    skipped: list[str]


class PayoutRow(BaseModel):
    id: int
    restaurant_id: int
    restaurant_name: str
    status: str
    amount_paise: int
    order_count: int
    created_at: datetime
    released_at: datetime | None = None
    paid_at: datetime | None = None
    last_error: str | None = None
    #: Whether a destination is registered. A queued batch for a restaurant with
    #: no beneficiary can still be released — registration happens then — but
    #: the screen should say which is which.
    beneficiary_id: str | None = None


class PayoutsOut(BaseModel):
    payouts: list[PayoutRow]
    #: ⚠️ THE COST OF "ABSORB IT", ON THE SCREEN. The decision on this feature
    #: was that a refund on an already-settled order is NOKVO's to eat rather
    #: than netted off the restaurant's next batch. That is uncapped, so it is
    #: shown rather than left to be discovered in a bank statement.
    absorbed_refund_orders: int
    absorbed_refund_paise: int
    #: Whether this deployment could send anything at all.
    payouts_enabled: bool
    gateway_configured: bool


@router.get("/payouts", response_model=PayoutsOut)
async def payouts(db: SessionDep, limit: int = 100) -> PayoutsOut:
    """Batches waiting to be released, and what has happened recently."""
    from sqlalchemy.orm import selectinload

    from app.models.payout import Payout
    from app.payouts import cashfree as payout_gateway
    from app.payouts.service import refunded_after_payout

    rows = (
        await db.execute(
            select(Payout, Restaurant.name)
            .join(Restaurant, Restaurant.id == Payout.restaurant_id)
            .options(selectinload(Payout.items))
            .order_by(Payout.id.desc())
            .limit(min(limit, 500))
        )
    ).all()

    absorbed = await refunded_after_payout(db)
    return PayoutsOut(
        payouts=[
            PayoutRow(
                id=p.id,
                restaurant_id=p.restaurant_id,
                restaurant_name=name,
                status=p.status.value,
                amount_paise=int(p.amount_paise),
                order_count=int(p.order_count),
                created_at=p.created_at,
                released_at=p.released_at,
                paid_at=p.paid_at,
                last_error=p.last_error,
                beneficiary_id=p.beneficiary_id,
            )
            for p, name in rows
        ],
        absorbed_refund_orders=absorbed["orders"],
        absorbed_refund_paise=absorbed["paise"],
        payouts_enabled=settings.payouts_enabled,
        gateway_configured=payout_gateway.configured(),
    )


@router.post("/payouts/build", response_model=PayoutsOut)
async def build_payouts(db: SessionDep, actor: UltraAdmin) -> PayoutsOut:
    """Compute batches now, rather than waiting for the loop.

    Queues only — nothing is sent. Safe to press twice: an order already in a
    live batch cannot be claimed by a second one.
    """
    from app.payouts.service import build_batches

    built = await build_batches(db, minimum_paise=settings.payout_minimum_paise)
    if built:
        record(
            db,
            actor=actor,
            action="payouts.built",
            target_type="payout",
            target_id=None,
            detail={
                "batches": len(built),
                "paise": sum(int(p.amount_paise) for p in built),
            },
        )
        await db.commit()
    return await payouts(db)


@router.post("/payouts/{payout_id}/release", response_model=PayoutRow)
async def release_payout(
    payout_id: int, db: SessionDep, actor: UltraAdmin
) -> PayoutRow:
    """Send one batch. ⚠️ THIS MOVES MONEY AND CANNOT BE UNDONE.

    ⚠️ **AUDITED BEFORE THE CALL, NOT AFTER.** Who pressed it is the fact worth
    keeping even when the transfer then fails — especially then. The audit row
    is written in the same transaction the release runs in, so there is no
    outcome in which money moved and nobody is recorded as having sent it.
    """
    from app.models.payout import Payout
    from app.payouts import cashfree as payout_gateway
    from app.payouts.service import release

    payout = await db.get(Payout, payout_id)
    if payout is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "No such payout.")

    record(
        db,
        actor=actor,
        action="payout.released",
        target_type="payout",
        target_id=payout.id,
        detail={
            "restaurant_id": payout.restaurant_id,
            "paise": int(payout.amount_paise),
            "orders": int(payout.order_count),
            "transfer_id": payout.transfer_id,
        },
    )
    await db.commit()

    try:
        await release(db, payout)
    except payout_gateway.CashfreeError as exc:
        # Verbatim: "beneficiary not found", "IP not whitelisted" and
        # "insufficient balance" need three different people to do three
        # different things, and a paraphrase loses which.
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(exc)) from None

    restaurant = await db.get(Restaurant, payout.restaurant_id)
    return PayoutRow(
        id=payout.id,
        restaurant_id=payout.restaurant_id,
        restaurant_name=restaurant.name if restaurant else "",
        status=payout.status.value,
        amount_paise=int(payout.amount_paise),
        order_count=int(payout.order_count),
        created_at=payout.created_at,
        released_at=payout.released_at,
        paid_at=payout.paid_at,
        last_error=payout.last_error,
        beneficiary_id=payout.beneficiary_id,
    )


@router.get("/settlements", response_model=list[SettlementRow])
async def settlements(db: SessionDep) -> list[SettlementRow]:
    """Every restaurant owed money, oldest debt first."""
    from app.orders.settlements import owed_by_restaurant

    return [
        SettlementRow(
            **{k: v for k, v in row.items() if k != "by_mode"},
            by_mode=[SettlementModeRow(**m) for m in row["by_mode"]],
        )
        for row in await owed_by_restaurant(db)
    ]


@router.get(
    "/settlements/{restaurant_id}", response_model=list[SettlementOrderRow]
)
async def settlement_orders(
    restaurant_id: int, db: SessionDep
) -> list[SettlementOrderRow]:
    """The orders behind one balance, to check before transferring."""
    from app.orders.settlements import owed_orders

    return [
        SettlementOrderRow(
            code=o.code,
            paid_at=o.paid_at,
            # ⚠️ ON EVERY LINE SINCE §212. A ₹0 fee is correct on a second
            # dine-in round and looks like a bug on a delivery, and without the
            # mode there is no way to tell those apart from this screen.
            mode=o.fulfilment_mode.value if o.fulfilment_mode else "delivery",
            total_paise=int(o.total_paise),
            fee_paise=int(o.service_paise or 0),
            share_paise=int(o.total_paise) - int(o.service_paise or 0),
        )
        for o in await owed_orders(db, restaurant_id)
    ]


@router.post("/settlements/{restaurant_id}", response_model=SettleOut)
async def settle(
    restaurant_id: int, body: SettleIn, db: SessionDep, actor: UltraAdmin
) -> SettleOut:
    """Record a bank transfer against the orders it covered.

    ⚠️ AUDITED, BECAUSE IT IS AN ASSERTION ABOUT MONEY LEAVING A BANK ACCOUNT
    THAT THIS SYSTEM CANNOT VERIFY. Nothing here checks the transfer happened;
    a person is saying it did, and the audit row is who said so and when.
    """
    from app.orders.settlements import mark_settled

    result = await mark_settled(db, restaurant_id, body.codes)
    if result["settled"]:
        record(
            db,
            actor=actor,
            action="restaurant.settled_manually",
            target_type="restaurant",
            target_id=restaurant_id,
            detail={
                "orders": result["settled"],
                "paise": result["settled_paise"],
            },
        )
        await db.commit()
    return SettleOut(**result)
