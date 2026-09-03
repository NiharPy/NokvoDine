"""Enrol a staff account's second factor, from a terminal.

    python -m app.mfa status
    python -m app.mfa enrol nihar
    python -m app.mfa grace nihar [days]
    python -m app.mfa revoke nihar

⚠️ THIS IS THE BREAK-GLASS PATH, NOT THE ORDINARY ONE. Staff enrol from the
browser now — `/api/auth/mfa/enrol`, reachable from any signed-in session. This
module is for the account that cannot sign in AT ALL to reach that, which is the
one case a web flow structurally cannot serve.

It began as the only path, when enforcement had no grace period and every staff
account would have been locked out the moment the enforcing code shipped. That
design made correct operation depend on process being perfect exactly once, so
it was replaced: `users.mfa_grace_ends_at` gives an unenrolled account a
bounded window in which Google alone — no second factor — signs them in, and
`grace` below is how one is opened.

    python -m app.mfa status            who is enrolled, who is on a window
    python -m app.mfa grace <name>      open a window for somebody locked out
    python -m app.mfa enrol <name>      out-of-band enrolment, prints the QR

⚠️ THE SAME TRUST BOUNDARY AS `app/promote.py`, AND FOR ITS REASON: "whoever can
run this can already read every row directly, so the CLI grants nothing they did
not have." There is no HTTP route that mints a secret without an existing
session, because that would be a way to enrol somebody else's account.

⚠️ THE SECRET AND THE RECOVERY CODES ARE PRINTED ONCE AND STORED NOWHERE in a
form anybody can read back. The secret is Fernet-encrypted, the codes are
hashed. Losing them means re-enrolling, which is one command; recovering them is
impossible, which is the point.
"""

from __future__ import annotations

import asyncio
import sys

from sqlalchemy import select

from app.core import mfa
from app.core.db import SessionLocal
from app.models import MFACredential, RecoveryCode, User, UserRole
from app.models.user import normalize_name


async def _user(db, name: str) -> User | None:
    return await db.scalar(
        select(User).where(User.name == normalize_name(name))
    )


async def status(db) -> int:
    """Every account that MFA applies to, and whether it is ready."""
    rows = (
        (
            await db.execute(
                select(User)
                .where(User.role.in_(mfa.ENFORCED_ROLES))
                .order_by(User.id)
            )
        )
        .scalars()
        .all()
    )
    if not rows:
        print("no superadmin or ultraadmin accounts exist")
        return 0

    print(f"{'account':<20} {'role':<12} {'mfa':<12} {'codes':<7} grace")
    blocked = 0
    on_grace: list[str] = []
    for user in rows:
        enrolled = await mfa.is_enrolled(db, user)
        left = len(
            (
                await db.execute(
                    select(RecoveryCode).where(
                        RecoveryCode.user_id == user.id,
                        RecoveryCode.used_at.is_(None),
                    )
                )
            )
            .scalars()
            .all()
        )
        # ⚠️ GRACE IS SHOWN EVEN WHEN ENROLLED, because "enrolled AND carrying an
        # open window" is a state worth seeing rather than one to hide. It is
        # harmless — `gate` ignores the window once enrolled — but a window left
        # open on a working account is still a window somebody should close.
        window = "-"
        if user.mfa_grace_ends_at is not None:
            open_now = mfa.in_grace(user)
            window = (
                f"until {user.mfa_grace_ends_at:%Y-%m-%d %H:%M}"
                if open_now
                else "expired"
            )
            if open_now and not enrolled:
                on_grace.append(user.name)

        if not enrolled and not mfa.in_grace(user):
            blocked += 1
        print(
            f"{user.name:<20} {user.role.value:<12} "
            f"{'enrolled' if enrolled else 'NOT ENROLLED':<12} "
            f"{(left if enrolled else '-'):<7} {window}"
        )

    if on_grace:
        # Google alone reaches the console for these accounts right now.
        print()
        print(
            f"⚠️  {len(on_grace)} account(s) sign in with GOOGLE ALONE until "
            f"their window closes:\n    {', '.join(on_grace)}"
        )
    if blocked:
        print()
        print(
            f"⚠️  {blocked} account(s) CANNOT SIGN IN — no second factor and no "
            f"open window.\n    `python -m app.mfa grace <name>` opens one."
        )
    return 0


async def enrol(db, name: str) -> int:
    user = await _user(db, name)
    if user is None:
        print(f"refused: no account named {normalize_name(name)!r}", file=sys.stderr)
        return 1
    if user.role not in mfa.ENFORCED_ROLES:
        # Not an error — just pointless, and worth saying rather than doing.
        print(
            f"refused: {user.name} is {user.role.value}; MFA is enforced only "
            f"for {', '.join(r.value for r in mfa.ENFORCED_ROLES)}",
            file=sys.stderr,
        )
        return 1

    already = await db.scalar(
        select(MFACredential).where(MFACredential.user_id == user.id)
    )
    if already is not None:
        print(
            f"⚠️  {user.name} is already enrolled. Re-enrolling REPLACES the "
            f"secret and invalidates every unused recovery code."
        )
        if input("    type the username to confirm: ").strip() != user.name:
            print("aborted")
            return 1

    secret, codes = await mfa.enrol(db, user, confirmed=True)
    uri = mfa.provisioning_uri(secret, user.name)

    print()
    print(mfa.qr_ascii(uri))
    print(f"  account : {user.name} ({user.role.value})")
    print(f"  secret  : {secret}")
    print()
    print("  Scan the code above, or type the secret in by hand.")
    print()
    print("  RECOVERY CODES — each works once, and only once:")
    for code in codes:
        print(f"    {code}")
    print()
    print("  ⚠️  This is the only time any of it is shown. Put the recovery")
    print("     codes somewhere that is not this machine — a password manager")
    print("     is fine, but not one this same laptop can unlock unattended.")
    return 0


async def grace(db, name: str, days: int = mfa.DEFAULT_GRACE_DAYS) -> int:
    """Open a Google-alone window for somebody who cannot enrol yet.

    ⚠️ THIS REDUCES AN ACCOUNT TO ONE FACTOR FOR THE LENGTH OF THE WINDOW. It is
    the repair for a lost phone or a missed enrolment, and it is deliberately a
    thing a human does on purpose, to one named account, for a stated number of
    days — never a default, never a global setting, and never longer than the
    problem it is solving.
    """
    user = await _user(db, name)
    if user is None:
        print(f"refused: no account named {normalize_name(name)!r}", file=sys.stderr)
        return 1
    if user.role not in mfa.ENFORCED_ROLES:
        print(
            f"refused: {user.name} is {user.role.value}; MFA does not apply, so "
            f"a window would mean nothing",
            file=sys.stderr,
        )
        return 1
    if await mfa.is_enrolled(db, user):
        # Not refused — just useless, and saying so beats appearing to work.
        print(
            f"{user.name} is already enrolled; a window would be ignored. Use "
            f"`revoke` first if they have lost their authenticator."
        )
        return 0

    ends = await mfa.grant_grace(db, user, days=days)
    print(
        f"{user.name} may sign in with GOOGLE ALONE until "
        f"{ends:%Y-%m-%d %H:%M} UTC ({days} days).\n"
        f"They should enrol from the console before then; the window closes "
        f"itself the moment they do."
    )
    return 0


async def revoke(db, name: str) -> int:
    """Remove a second factor.

    ⚠️ THIS LOCKS THE ACCOUNT OUT, it does not open it. With enforcement live,
    an account with no credential cannot sign in — so this is how a lost phone
    is handled BEFORE a re-enrol, not a way to get past the check.
    """
    user = await _user(db, name)
    if user is None:
        print(f"refused: no account named {normalize_name(name)!r}", file=sys.stderr)
        return 1

    credential = await db.scalar(
        select(MFACredential).where(MFACredential.user_id == user.id)
    )
    if credential is None:
        print(f"{user.name} has no second factor")
        return 0

    await db.delete(credential)
    for code in (
        await db.execute(
            select(RecoveryCode).where(RecoveryCode.user_id == user.id)
        )
    ).scalars():
        await db.delete(code)
    await db.commit()
    print(f"revoked. {user.name} CANNOT SIGN IN until they enrol again.")
    return 0


async def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0

    command, rest = argv[0], argv[1:]
    async with SessionLocal() as db:
        if command == "status":
            return await status(db)
        if command in ("enrol", "enroll") and rest:
            return await enrol(db, rest[0])
        if command == "grace" and rest:
            days = int(rest[1]) if len(rest) > 1 and rest[1].isdigit() else mfa.DEFAULT_GRACE_DAYS
            return await grace(db, rest[0], days)
        if command == "revoke" and rest:
            return await revoke(db, rest[0])

    print(__doc__, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
