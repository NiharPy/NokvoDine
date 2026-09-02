"""Enrol a staff account's second factor, from a terminal.

    python -m app.mfa status
    python -m app.mfa enrol nihar
    python -m app.mfa revoke nihar

⚠️ THIS EXISTS BECAUSE ENFORCEMENT HAS NO GRACE PERIOD. A superadmin or
ultraadmin without a second factor cannot sign in at all — no half-authenticated
session, no enrolment screen reachable without a code. That is the stricter and
safer choice, and it has exactly one consequence: **the accounts that exist
today would be locked out the moment the enforcing code ships.**

So enrolment happens here, out of band, BEFORE that code is deployed. The order
is not reversible by a rollback: §70's pipeline restores containers, not your
ability to sign in to the console that manages them.

    1. deploy this module and the tables            nothing is enforced yet
    2. `python -m app.mfa enrol <you>`              scan the QR, keep the codes
    3. `python -m app.mfa status`                   confirm every staff account
    4. only then deploy the enforcement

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

    print(f"{'account':<20} {'role':<12} {'mfa':<12} recovery codes left")
    blocked = 0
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
        if not enrolled:
            blocked += 1
        print(
            f"{user.name:<20} {user.role.value:<12} "
            f"{'enrolled' if enrolled else 'NOT ENROLLED':<12} {left if enrolled else '-'}"
        )

    if blocked:
        # ⚠️ THE WHOLE REASON THIS SUBCOMMAND EXISTS. Deploying the enforcement
        # with a row in this state locks that person out permanently.
        print()
        print(
            f"⚠️  {blocked} account(s) would be LOCKED OUT by the enforcement.\n"
            f"    Enrol them before deploying it."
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
    print("     codes somewhere that is not this machine and not the password")
    print("     manager holding the password they are meant to back up.")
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
        if command == "revoke" and rest:
            return await revoke(db, rest[0])

    print(__doc__, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
