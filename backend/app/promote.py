"""Create a staff account, grant a role, or attach an account to a restaurant.

    python -m app.promote harish --create --superadmin --google-email harish@nokvo.org
    python -m app.promote --create --ultraadmin --google-email harish@nokvo.org
    python -m app.promote harish --superadmin
    python -m app.promote harish --ultraadmin
    python -m app.promote harish --google-email harish@nokvo.org
    python -m app.promote raju --restaurant paradise-secunderabad
    python -m app.promote raju --demote
    python -m app.promote --audit

README §76. THERE IS NO PASSWORD ANYWHERE IN THIS SYSTEM. `--create` now
REQUIRES `--google-email`, because an account with neither a password nor a
provisioned Google address is one nobody can ever sign into — the same trap
this module's own "refuses rather than creates" rule exists to close for a
typo'd username, applied to the credential instead. `--google-email` is
validated against `settings.staff_email_domains` at creation and at every
standalone re-provisioning, for the identical reason `_google_account_for`
(`app/api/auth.py`) checks it at bind: this is the moment privilege is
granted, so it is the moment that must fail closed.

`--google-email` on an EXISTING account is the recovery path too — a new
Workspace address, an offboarded-and-reissued one — since sign-in itself never
rebinds a subject once one exists (`app/api/auth.py:_google_account_for`). It
stores the address and clears any bound subject, so the NEXT Google sign-in
that matches it binds fresh.

`--audit` is the standing report of who is bound — not a cutover gate any
more (there is no second door left to gate), just the answer to "who can
actually sign in right now" that an operator asks during an incident.

THE BOOTSTRAP PROBLEM. There is no admin to promote the first admin, so the
first superadmin has to be minted by somebody with database access. That is not
a gap — it is the correct trust boundary. Whoever can run this can already read
every row directly, so the CLI grants nothing they did not have.

IT IS ALSO THE ONLY WAY A STAFF ACCOUNT IS CREATED OUTSIDE THE CONSOLE, since
2026-08-27 for the route and 2026-09-03 for the credential: `POST
/api/auth/signup` is gone, `POST /api/auth/login` is gone, and `--create` is
what an operator uses when there is no ultraadmin session yet to use `/ultra`
instead. Nothing self-serve makes an account.

A USERNAME IS OPTIONAL ON `--create`. An ultraadmin in `/ultra` never types
one — the console derives it from the email, the same rule
`app/api/ultra.py:derive_username` applies, so there is exactly one idea of
what a derived name looks like. Passing one here is for an operator who wants
a specific name; leaving it out gets the same default the console would have
picked.

REFUSES RATHER THAN CREATES, UNLESS ASKED. An unknown username is a typo, and a
typo that silently creates a superadmin account is the worst possible outcome
for a tool whose entire job is granting privilege — so creating one takes a
flag that says so.
"""

from __future__ import annotations

import asyncio
import re
import sys

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.core.config import settings
from app.core.db import SessionLocal
from app.identity.google import is_org_address
from app.models import Restaurant, User, UserRole, normalize_name
from app.schemas.auth import NAME_PATTERN


class PromoteError(RuntimeError):
    """Something the operator can fix. Printed, never traced."""


async def promote(
    username: str | None,
    *,
    create: bool = False,
    superadmin: bool = False,
    ultraadmin: bool = False,
    demote: bool = False,
    restaurant_slug: str | None = None,
    google_email: str | None = None,
) -> str:
    """Apply the change and return a one-line description of what happened."""
    if (superadmin or ultraadmin) and demote:
        raise PromoteError("--demote is the opposite of granting a role; pick one")
    if superadmin and ultraadmin:
        raise PromoteError(
            "--superadmin and --ultraadmin are two tiers; pick the one you mean"
        )
    if not (create or superadmin or ultraadmin or demote or restaurant_slug or google_email):
        raise PromoteError(
            "nothing to do: pass --create, --superadmin, --ultraadmin, "
            "--demote, --restaurant or --google-email"
        )

    async with SessionLocal() as db:
        changes: list[str] = []

        # ⚠️ A USERNAME MAY NOT EXIST YET. `--create` with no positional
        # argument derives one from `--google-email` below, so there is
        # nothing to look up by name until that happens.
        user: User | None = None
        name: str | None = None
        if username is not None:
            name = normalize_name(username)
            user = (
                await db.execute(select(User).where(User.name == name))
            ).scalar_one_or_none()
        elif not create:
            raise PromoteError(
                "a username is required unless you are creating an account "
                "with --create (which can derive one from --google-email)"
            )

        if user is not None and create:
            # Never silently reuse. "It already existed" and "I made it" have
            # different consequences for whoever runs this, and only one of
            # them means the address they just typed is now the account's.
            raise PromoteError(f"{name!r} already exists; drop --create")

        if user is None and create:
            if not google_email:
                raise PromoteError(
                    "--create needs --google-email <addr>@<org domain> — "
                    "there is no password to fall back to any more"
                )
            address = google_email.strip().lower()
            if "@" not in address or address.startswith("@") or address.endswith("@"):
                raise PromoteError("that doesn't look like an email address")
            if not is_org_address(address):
                domains = ", ".join(settings.staff_email_domains) or "(none configured)"
                raise PromoteError(
                    f"{address!r} is not on an allowed domain ({domains})"
                )

            if name is not None:
                if not re.match(NAME_PATTERN, name) or not 3 <= len(name) <= 32:
                    raise PromoteError(
                        "a name is 3-32 characters of letters, numbers, dots, "
                        "hyphens and underscores"
                    )
            else:
                from app.api.ultra import derive_username

                name = await derive_username(db, address)

            # STAFF ONLY, and the CLI does not offer to make anything else.
            # A restaurant owner's account is created by the Embedded Signup
            # that connects them, keyed to the Facebook identity they proved —
            # one made here would have no way to sign in with WhatsApp, since
            # that path is keyed to `restaurants.owner_phone`, not to a name.
            role = UserRole.owner
            if ultraadmin:
                role = UserRole.ultraadmin
            elif superadmin:
                role = UserRole.superadmin

            user = User(
                name=name,
                role=role,
                restaurant_id=None,
                google_email=address,
            )
            db.add(user)
            try:
                await db.flush()
            except IntegrityError:
                # ⚠️ THE EMAIL IS UNIQUE AND THE NAME LOOKUP ABOVE CANNOT SEE
                # IT COLLIDE — `derive_username` only avoids a NAME collision,
                # and a second `--create` for an address already provisioned
                # under a different name would otherwise surface as a raw
                # traceback instead of an operator-readable refusal.
                await db.rollback()
                raise PromoteError(
                    f"{address!r} is already provisioned for a different account"
                ) from None
            changes.append(f"created (id {user.id}, {role.value}, provisioned for {address})")
            # Recorded by the create itself; saying "role -> superadmin" or
            # "google email -> ..." again below would read as two changes to
            # one new row.
            superadmin = ultraadmin = False
            google_email = None

        assert user is not None  # every path above either found or made one

        if superadmin:
            if user.role is UserRole.superadmin:
                changes.append("already a superadmin")
            else:
                # ⚠️ THIS CAN BE A DEMOTION. `is_superadmin` is true for an
                # ultraadmin too, so testing it here would silently report
                # "already a superadmin" while leaving the higher tier in place
                # — and an operator trying to take the tier away would believe
                # they had. The role is compared exactly, and a step down is
                # named as one.
                was = user.role
                user.role = UserRole.superadmin
                changes.append(
                    "role -> superadmin"
                    + (" (DOWN from ultraadmin)" if was is UserRole.ultraadmin else "")
                )

        if ultraadmin:
            if user.role is UserRole.ultraadmin:
                changes.append("already an ultraadmin")
            else:
                user.role = UserRole.ultraadmin
                changes.append("role -> ultraadmin")

        if demote:
            if not user.is_superadmin:
                changes.append("already an owner")
            else:
                user.role = UserRole.owner
                changes.append("role -> owner")

        if restaurant_slug is not None:
            restaurant = (
                await db.execute(
                    select(Restaurant).where(Restaurant.slug == restaurant_slug)
                )
            ).scalar_one_or_none()
            if restaurant is None:
                # Named rather than silently skipped: attaching to nothing looks
                # identical to attaching correctly until the console 409s.
                raise PromoteError(f"no restaurant with slug {restaurant_slug!r}")
            user.restaurant_id = restaurant.id
            changes.append(f"restaurant -> {restaurant.slug} (id {restaurant.id})")

        if google_email is not None:
            # ⚠️ CLEARS ANY BOUND SUBJECT. Re-provisioning is also the recovery
            # path — a staff member's Google identity changed, or they were
            # bound to the wrong address by mistake — and the next Google
            # sign-in that matches this address is what rebinds, never this
            # command itself (`app/api/auth.py:_google_account_for`).
            #
            # ⚠️ DOMAIN-CHECKED HERE TOO, same reasoning as `--create`: this is
            # the moment privilege is (re-)granted, not the moment it is used.
            address = google_email.strip().lower()
            if "@" not in address or address.startswith("@") or address.endswith("@"):
                raise PromoteError("that doesn't look like an email address")
            if not is_org_address(address):
                domains = ", ".join(settings.staff_email_domains) or "(none configured)"
                raise PromoteError(
                    f"{address!r} is not on an allowed domain ({domains})"
                )
            user.google_email = address
            user.google_sub = None
            changes.append(
                f"google email -> {address} (binds on next Google sign-in)"
            )

        await db.commit()
        return f"{name}: " + ", ".join(changes)


async def audit() -> str:
    """Every staff row, and whether it has bound a Google account.

    README §76. THE STANDING REPORT, NOT A CUTOVER GATE ANY MORE — there is no
    second door left for a flag to gate. It is what an operator asks during an
    incident, or before reaching for `--google-email` to fix a row that reads
    `NOT PROVISIONED`.
    """
    async with SessionLocal() as db:
        rows = (
            await db.execute(
                select(User)
                .where(User.role.in_((UserRole.superadmin, UserRole.ultraadmin)))
                .order_by(User.name)
            )
        ).scalars().all()

    if not rows:
        return "no staff accounts"

    lines = []
    for user in rows:
        if user.google_sub is not None:
            state = "bound"
        elif user.google_email is not None:
            state = f"provisioned ({user.google_email}), not yet signed in"
        else:
            state = "NOT PROVISIONED"
        lines.append(f"{user.name:<24} {user.role.value:<11} {state}")
    return "\n".join(lines)


def _parse(argv: list[str]) -> dict:
    if argv and not argv[0].startswith("-"):
        username: str | None = argv[0]
        rest = argv[1:]
    else:
        username = None
        rest = argv

    options = {
        "username": username,
        "create": "--create" in rest,
        "superadmin": "--superadmin" in rest,
        "ultraadmin": "--ultraadmin" in rest,
        "demote": "--demote" in rest,
        "restaurant_slug": None,
        "google_email": None,
    }

    if username is None and not options["create"]:
        raise PromoteError(
            "usage: python -m app.promote [<username>] [--create] "
            "[--google-email <addr>@<org domain>] "
            "[--superadmin | --ultraadmin | --demote] "
            "[--restaurant <slug>]"
        )

    if "--restaurant" in rest:
        index = rest.index("--restaurant")
        if index + 1 >= len(rest):
            raise PromoteError("--restaurant needs a slug")
        options["restaurant_slug"] = rest[index + 1]
    if "--google-email" in rest:
        index = rest.index("--google-email")
        if index + 1 >= len(rest):
            raise PromoteError("--google-email needs an address")
        options["google_email"] = rest[index + 1]
    return options


if __name__ == "__main__":
    try:
        # `--audit` is a report, not a mutation, and takes no username — kept
        # out of `_parse`/`promote()` rather than folded in, so a typo'd
        # username can never be silently swallowed by the audit branch.
        if "--audit" in sys.argv[1:]:
            result = asyncio.run(audit())
        else:
            result = asyncio.run(promote(**_parse(sys.argv[1:])))
    except PromoteError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    print(result)
