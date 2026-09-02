"""The sign-in gate: enrolment, the grace window, and where it does not apply.

⚠️ THE GRACE WINDOW IS A REAL WEAKENING AND THESE TESTS ARE ITS BOUNDARY. It
exists because hard enforcement made correct operation depend on process being
perfect once — one unenrolled colleague, or one phone broken the day before a
deploy, and the repair was editing `users` in production. The window buys that
back, and every test here is about it not buying anything else.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import pyotp
import pytest

from app.core import mfa
from app.core.security import hash_password
from app.models import UserRole

pytestmark = pytest.mark.asyncio

PASSWORD = "a-long-enough-password"


@pytest.fixture(autouse=True)
def _fresh_attempt_budget():
    """⚠️ THE ATTEMPT WINDOW IS PROCESS-GLOBAL AND THE DATABASE IS NOT.

    Every test gets a fresh in-memory database whose user ids restart at 1, so
    without this a limiter keyed on `mfa:1` carries one test's failed codes into
    the next and the failure surfaces as an unrelated 429.
    """
    from app.api.auth import _MFA_ATTEMPTS

    _MFA_ATTEMPTS.reset()
    yield
    _MFA_ATTEMPTS.reset()


async def _staff(make_user, db, name="staff", role=UserRole.superadmin, grace=None):
    user = await make_user(name, role=role, password_hash=hash_password(PASSWORD))
    if grace is not None:
        user.mfa_grace_ends_at = grace
        await db.commit()
        await db.refresh(user)
    return user


def _code(secret: str) -> str:
    return pyotp.TOTP(secret, interval=mfa.STEP_SECONDS).at(int(time.time()))


async def _login(client, name, password=PASSWORD, code=None):
    body = {"name": name, "password": password}
    if code is not None:
        body["code"] = code
    return await client.post("/api/auth/login", json=body)


# ---------------------------------------------------------------- enrolled


async def test_an_enrolled_account_must_supply_a_code(client, db, make_user):
    user = await _staff(make_user, db)
    await mfa.enrol(db, user, confirmed=True)

    r = await _login(client, user.name)
    assert r.status_code == 428, r.text
    assert "authenticator" in r.json()["detail"].lower()


async def test_428_not_401_because_the_password_was_right(client, db, make_user):
    """⚠️ THE TWO MEAN DIFFERENT THINGS TO THE FORM.

    401 tells the person their password was wrong and the field should clear.
    428 says it was right and one more thing is needed. Collapsing them makes
    the browser call a correct password incorrect.
    """
    user = await _staff(make_user, db)
    await mfa.enrol(db, user, confirmed=True)

    assert (await _login(client, user.name)).status_code == 428
    assert (await _login(client, user.name, password="wrong")).status_code == 401


async def test_a_correct_code_signs_in(client, db, make_user):
    user = await _staff(make_user, db)
    secret, _ = await mfa.enrol(db, user, confirmed=True)

    r = await _login(client, user.name, code=_code(secret))
    assert r.status_code == 200, r.text
    assert r.json()["name"] == user.name


async def test_a_wrong_code_is_refused(client, db, make_user):
    user = await _staff(make_user, db)
    await mfa.enrol(db, user, confirmed=True)

    assert (await _login(client, user.name, code="000000")).status_code == 401


async def test_a_replayed_code_does_not_sign_in_twice(client, db, make_user):
    user = await _staff(make_user, db)
    secret, _ = await mfa.enrol(db, user, confirmed=True)
    code = _code(secret)

    assert (await _login(client, user.name, code=code)).status_code == 200
    assert (await _login(client, user.name, code=code)).status_code == 401


async def test_a_recovery_code_works_once_at_the_door(client, db, make_user):
    user = await _staff(make_user, db)
    _, codes = await mfa.enrol(db, user, confirmed=True)

    assert (await _login(client, user.name, code=codes[0])).status_code == 200
    assert (await _login(client, user.name, code=codes[0])).status_code == 401


# ------------------------------------------------------------ the window


async def test_grace_lets_an_unenrolled_account_in(client, db, make_user):
    user = await _staff(
        make_user, db, grace=datetime.now(UTC) + timedelta(days=3)
    )

    r = await _login(client, user.name)
    assert r.status_code == 200, r.text


async def test_an_expired_window_shuts_it_out(client, db, make_user):
    """One second past the deadline is past the deadline."""
    user = await _staff(
        make_user, db, grace=datetime.now(UTC) - timedelta(seconds=1)
    )

    r = await _login(client, user.name)
    assert r.status_code == 403
    assert "ultraadmin" in r.json()["detail"].lower()


async def test_no_window_at_all_is_refused(client, db, make_user):
    """⚠️ NULL IS NOT A WINDOW — the strict reading, which a migration cannot
    accidentally loosen."""
    user = await _staff(make_user, db)

    assert (await _login(client, user.name)).status_code == 403


async def test_grace_is_ignored_once_enrolled(client, db, make_user):
    """⚠️ ENROLMENT BEATS GRACE, ALWAYS.

    Otherwise somebody who lost their phone waits for a window instead of using
    a recovery code, and the second factor is optional in practice while looking
    mandatory in the code.
    """
    user = await _staff(
        make_user, db, grace=datetime.now(UTC) + timedelta(days=30)
    )
    await mfa.enrol(db, user, confirmed=True)

    assert (await _login(client, user.name)).status_code == 428


async def test_an_unconfirmed_enrolment_still_counts_as_unenrolled(
    client, db, make_user
):
    """A half-scanned QR must not lock somebody out of their own window."""
    user = await _staff(
        make_user, db, grace=datetime.now(UTC) + timedelta(days=3)
    )
    await mfa.enrol(db, user)  # no `confirmed=True`

    assert (await _login(client, user.name)).status_code == 200


# ------------------------------------------------------------- who it hits


async def test_owners_are_untouched(client, db, make_user, restaurant):
    """Owners sign in with Facebook and are refused a password anyway — the MFA
    gate must not be what refuses them, or the message would be wrong."""
    owner = await make_user(
        "kitchen", role=UserRole.owner, password_hash=hash_password(PASSWORD)
    )

    r = await _login(client, owner.name)
    assert r.status_code == 403
    assert "Facebook" in r.json()["detail"]


async def test_ultraadmin_is_gated_too(client, db, make_user):
    user = await _staff(make_user, db, name="boss", role=UserRole.ultraadmin)
    await mfa.enrol(db, user, confirmed=True)

    assert (await _login(client, user.name)).status_code == 428


# ------------------------------------------------------------- the budget


async def test_code_attempts_are_limited_per_account(client, db, make_user):
    """⚠️ PER ACCOUNT, NOT PER ADDRESS.

    Six digits is a million guesses and an IP is free to rotate, so budgeting
    per address would leave the code space effectively open.
    """
    user = await _staff(make_user, db)
    await mfa.enrol(db, user, confirmed=True)

    codes = [await _login(client, user.name, code="000000") for _ in range(12)]
    statuses = [r.status_code for r in codes]
    assert 429 in statuses, statuses
    # And it is the ACCOUNT that ran out, not the client: a different account
    # from the same client still gets its own budget.
    other = await _staff(make_user, db, name="other")
    await mfa.enrol(db, other, confirmed=True)
    assert (await _login(client, other.name, code="000000")).status_code == 401


# --------------------------------------------------------- web enrolment


async def test_a_staff_member_can_enrol_from_the_browser(client, db, make_user, sign_in):
    """⚠️ THE WINDOW WOULD BE USELESS WITHOUT THIS. A banner saying "enrol now"
    that points at a terminal command is not a route out of anything."""
    user = await _staff(
        make_user, db, grace=datetime.now(UTC) + timedelta(days=3)
    )
    sign_in(client, user)

    status = (await client.get("/api/auth/mfa")).json()
    assert status["required"] is True and status["enrolled"] is False

    body = (await client.post("/api/auth/mfa/enrol")).json()
    assert body["secret"] and body["uri"].startswith("otpauth://")
    assert len(body["recovery_codes"]) == mfa.RECOVERY_CODES

    # Not enrolled until a code is proven.
    assert (await client.get("/api/auth/mfa")).json()["enrolled"] is False

    r = await client.post(
        "/api/auth/mfa/confirm", json={"code": _code(body["secret"])}
    )
    assert r.status_code == 200, r.text
    assert r.json()["enrolled"] is True


async def test_confirming_closes_the_grace_window(client, db, make_user, sign_in):
    """⚠️ THE WEAKER CREDENTIAL MUST NOT OUTLIVE ITS REASON TO EXIST."""
    user = await _staff(
        make_user, db, grace=datetime.now(UTC) + timedelta(days=30)
    )
    sign_in(client, user)

    secret = (await client.post("/api/auth/mfa/enrol")).json()["secret"]
    await client.post("/api/auth/mfa/confirm", json={"code": _code(secret)})

    await db.refresh(user)
    assert user.mfa_grace_ends_at is None


async def test_a_bad_confirmation_does_not_enrol(client, db, make_user, sign_in):
    user = await _staff(make_user, db)
    sign_in(client, user)
    await client.post("/api/auth/mfa/enrol")

    r = await client.post("/api/auth/mfa/confirm", json={"code": "000000"})
    assert r.status_code == 400
    assert (await client.get("/api/auth/mfa")).json()["enrolled"] is False


async def test_an_owner_cannot_enrol(client, db, make_user, sign_in):
    owner = await make_user("kitchen2", role=UserRole.owner)
    sign_in(client, owner)

    assert (await client.post("/api/auth/mfa/enrol")).status_code == 403
