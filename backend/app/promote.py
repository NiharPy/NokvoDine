"""Create a staff account, grant a role, or attach an account to a restaurant.

    python -m app.promote harish --create --superadmin
    python -m app.promote harish --superadmin
    python -m app.promote harish --create --ultraadmin
    python -m app.promote harish --set-password
    python -m app.promote raju --restaurant paradise-secunderabad
    python -m app.promote raju --demote

THE BOOTSTRAP PROBLEM. There is no admin to promote the first admin, so the
first superadmin has to be minted by somebody with database access. That is not
a gap — it is the correct trust boundary. Whoever can run this can already read
every row directly, so the CLI grants nothing they did not have.

IT IS ALSO THE ONLY WAY A STAFF ACCOUNT IS CREATED, since 2026-08-27.
`POST /api/auth/signup` is gone, so `--create` is what replaces it. That is a
narrowing, not a convenience: an account now comes either from somebody with
database access, or from a restaurant owner proving their identity to Meta
during Embedded Signup. Nothing self-serve makes one.

`--create` NEVER TAKES THE PASSWORD AS AN ARGUMENT, because one passed on the
command line is in `~/.zsh_history` and in `ps` output for as long as the
process runs. It prompts when there is a terminal to prompt on, and otherwise
reads one line from stdin:

    printf '%s' "$PW" | python -m app.promote rep --create --superadmin

The stdin path is what makes this usable from a script, a container, or any
harness that runs commands without a TTY — where `getpass` raises `EOFError`
rather than falling back, and the tool would otherwise simply not work.

IT ALSO REPLACES THE AUTO-ATTACH. `signup()` used to guess a restaurant when
exactly one existed, which handed anonymous strangers a real tenant's console.
Attaching is now an explicit act by somebody who already holds authority.

REFUSES RATHER THAN CREATES, UNLESS ASKED. An unknown username is a typo, and a
typo that silently creates a superadmin account is the worst possible outcome
for a tool whose entire job is granting privilege — so creating one takes a
flag that says so.
"""

from __future__ import annotations

import asyncio
import getpass
import re
import sys

from sqlalchemy import select

from app.core.db import SessionLocal
from app.core.security import hash_password
from app.models import Restaurant, User, UserRole, normalize_name
from app.schemas.auth import NAME_PATTERN


class PromoteError(RuntimeError):
    """Something the operator can fix. Printed, never traced."""


async def promote(
    username: str,
    *,
    create: bool = False,
    password: str | None = None,
    superadmin: bool = False,
    ultraadmin: bool = False,
    demote: bool = False,
    set_password: bool = False,
    restaurant_slug: str | None = None,
) -> str:
    """Apply the change and return a one-line description of what happened."""
    if (superadmin or ultraadmin) and demote:
        raise PromoteError("--demote is the opposite of granting a role; pick one")
    if superadmin and ultraadmin:
        raise PromoteError(
            "--superadmin and --ultraadmin are two tiers; pick the one you mean"
        )
    if create and set_password:
        raise PromoteError("--create already sets a password; drop --set-password")
    if not (create or superadmin or ultraadmin or demote or set_password or restaurant_slug):
        raise PromoteError(
            "nothing to do: pass --create, --set-password, --superadmin, "
            "--ultraadmin, --demote or --restaurant"
        )

    async with SessionLocal() as db:
        name = normalize_name(username)
        user = (
            await db.execute(select(User).where(User.name == name))
        ).scalar_one_or_none()

        changes: list[str] = []

        if user is not None and create:
            # Never silently reuse. "It already existed" and "I made it" have
            # different consequences for whoever runs this, and only one of
            # them means the password they just typed is now the account's.
            raise PromoteError(f"{name!r} already exists; drop --create")

        if user is None:
            if not create:
                raise PromoteError(
                    f"no console account named {name!r}. Pass --create to make "
                    "one, or check the spelling."
                )
            if not re.match(NAME_PATTERN, name) or not 3 <= len(name) <= 32:
                raise PromoteError(
                    "a name is 3-32 characters of letters, numbers, dots, "
                    "hyphens and underscores"
                )
            if not password or len(password) < 8:
                raise PromoteError("a password of at least 8 characters is required")

            # STAFF ONLY, and the CLI does not offer to make anything else.
            # A restaurant owner's account is created by the Embedded Signup
            # that connects them, keyed to the Facebook identity they proved —
            # one made here would have a password they never chose and no way
            # to sign in with it, since `login` refuses non-staff.
            role = UserRole.owner
            if ultraadmin:
                role = UserRole.ultraadmin
            elif superadmin:
                role = UserRole.superadmin

            user = User(
                name=name,
                password_hash=hash_password(password),
                role=role,
                restaurant_id=None,
            )
            db.add(user)
            await db.flush()
            changes.append(f"created (id {user.id}, {role.value})")
            # Recorded by the create itself; saying "role -> superadmin" as
            # well would read as two changes to one new row.
            superadmin = ultraadmin = False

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

        if set_password:
            # ⚠️ THE ONLY WAY BACK IN FOR A STAFF ACCOUNT THAT CANNOT SIGN IN.
            # `POST /api/auth/signup` is gone and the account panel that changes
            # a password sits BEHIND the login it would fix — so without this,
            # a forgotten or mistyped staff password had no remedy short of
            # editing `password_hash` by hand. Same trust boundary as the rest
            # of this module: whoever can run it can already read every row.
            #
            # ⚠️ IT DOES NOT TOUCH THE SECOND FACTOR. Resetting a password is
            # not a way around MFA — the enrolled authenticator still has to
            # answer, and `python -m app.mfa revoke` is a separate, deliberate
            # act. Folding the two together here would make one stolen laptop
            # enough to defeat both.
            if not password or len(password) < 8:
                raise PromoteError("a password of at least 8 characters is required")
            user.password_hash = hash_password(password)
            changes.append("password reset")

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

        await db.commit()
        return f"{name}: " + ", ".join(changes)


def _read_password() -> str:
    """From the terminal if there is one, otherwise from stdin. Never from argv.

    `getpass` cannot fall back on its own here: with no TTY it tries the echoing
    path, finds stdin is not interactive either, and raises `EOFError` — which
    is what happens under any harness that runs commands without a terminal.
    Reading a piped line instead keeps the password out of the process table and
    out of shell history, which was the whole reason for prompting.
    """
    if sys.stdin.isatty():
        first = getpass.getpass("password: ")
        if first != getpass.getpass("confirm: "):
            raise PromoteError("the two passwords do not match")
        return first

    piped = sys.stdin.readline().rstrip("\n")
    if not piped:
        raise PromoteError(
            "no terminal to prompt on and nothing on stdin. Pipe the password "
            "in:  printf '%s' \"$PW\" | python -m app.promote ... --create"
        )
    return piped


def _parse(argv: list[str]) -> dict:
    if not argv or argv[0].startswith("-"):
        raise PromoteError(
            "usage: python -m app.promote <username> [--create] "
            "[--set-password] [--superadmin | --ultraadmin | --demote] "
            "[--restaurant <slug>]"
        )
    options = {
        "username": argv[0],
        "create": "--create" in argv,
        "password": None,
        "superadmin": "--superadmin" in argv,
        "ultraadmin": "--ultraadmin" in argv,
        "demote": "--demote" in argv,
        "set_password": "--set-password" in argv,
        "restaurant_slug": None,
    }
    if options["create"] or options["set_password"]:
        options["password"] = _read_password()
    if "--restaurant" in argv:
        index = argv.index("--restaurant")
        if index + 1 >= len(argv):
            raise PromoteError("--restaurant needs a slug")
        options["restaurant_slug"] = argv[index + 1]
    return options


if __name__ == "__main__":
    try:
        result = asyncio.run(promote(**_parse(sys.argv[1:])))
    except PromoteError as exc:
        print(f"refused: {exc}", file=sys.stderr)
        raise SystemExit(1) from None
    print(result)
