"""The sign-in gate: enrolment, the grace window, and where it does not apply.

⚠️ THE GRACE WINDOW IS A REAL WEAKENING AND THESE TESTS ARE ITS BOUNDARY. It
exists because hard enforcement made correct operation depend on process being
perfect once — one unenrolled colleague, or one phone broken the day before a
deploy, and the repair was editing `users` in production. The window buys that
back, and every test here is about it not buying anything else.

README §76. DRIVEN THROUGH GOOGLE SIGN-IN, NOT A PASSWORD. There is no
password anywhere in this system any more — `mfa.gate` is exercised through
`POST /api/auth/google` and `POST /api/auth/google/mfa`, the same two-request
shape `tests/api/test_google_login.py` uses, via the `google` fixture in
`conftest.py`. Every account here is created already BOUND (`google_sub` set)
so a test can drive straight at the MFA gate without also exercising the
first-sign-in provisioning dance — that dance is `test_google_login.py`'s job.
"""

from __future__ import annotations

import time
from datetime import UTC, datetime, timedelta

import pyotp
import pytest

from app.core import mfa
from app.models import UserRole

pytestmark = pytest.mark.asyncio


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


async def _staff(make_user, db, *, name="staff", role=UserRole.superadmin, grace=None):
    user = await make_user(
        name,
        role=role,
        google_email=f"{name}@nokvo.org",
        google_sub=f"{name}-sub",
    )
    if grace is not None:
        user.mfa_grace_ends_at = grace
        await db.commit()
        await db.refresh(user)
    return user


def _code(secret: str) -> str:
    return pyotp.TOTP(secret, interval=mfa.STEP_SECONDS).at(int(time.time()))


async def _google_signin(client, google, user, code=None):
    """Sign in as `user` over the real two-request Google flow.

    ⚠️ MIRRORS THE SERVER'S OWN SHAPE, NOT A SHORTCUT. A code is never sent on
    the first request — Google's authorization code is already spent by the
    time somebody reaches for their phone, so the server always answers
    identity-then-428-then-redeem, and this helper walks exactly that path
    rather than a single combined call the real client could never make.
    """
    google.subject = user.google_sub
    google.email = user.google_email
    r = await client.post("/api/auth/google", json={"code": "c"})
    if r.status_code != 428:
        return r
    if code is None:
        return r
    pending = r.json()["pending"]
    return await client.post(
        "/api/auth/google/mfa", json={"pending": pending, "code": code}
    )


# ---------------------------------------------------------------- enrolled


async def test_an_enrolled_account_must_supply_a_code(client, db, make_user, google):
    user = await _staff(make_user, db)
    await mfa.enrol(db, user, confirmed=True)

    r = await _google_signin(client, google, user)
    assert r.status_code == 428, r.text
    assert "pending" in r.json()


async def test_428_carries_no_session_cookie(client, db, make_user, google):
    """⚠️ NEVER A COOKIE BEFORE THE SECOND FACTOR IS SATISFIED.

    428 says identity is proven and one more thing is owed — the `pending`
    token carries that proof forward, and a cookie set here would be a session
    minted before the second factor, which is the exact bug README §74 found
    in the old Facebook sign-in route.
    """
    user = await _staff(make_user, db)
    await mfa.enrol(db, user, confirmed=True)

    r = await _google_signin(client, google, user)
    assert r.status_code == 428
    assert "nokvo_session" not in client.cookies


async def test_a_correct_code_signs_in(client, db, make_user, google):
    user = await _staff(make_user, db)
    secret, _ = await mfa.enrol(db, user, confirmed=True)

    r = await _google_signin(client, google, user, code=_code(secret))
    assert r.status_code == 200, r.text
    assert r.json()["name"] == user.name


async def test_a_wrong_code_is_refused(client, db, make_user, google):
    user = await _staff(make_user, db)
    await mfa.enrol(db, user, confirmed=True)

    r = await _google_signin(client, google, user, code="000000")
    assert r.status_code == 401


async def test_a_replayed_code_does_not_sign_in_twice(client, db, make_user, google):
    user = await _staff(make_user, db)
    secret, _ = await mfa.enrol(db, user, confirmed=True)
    code = _code(secret)

    assert (await _google_signin(client, google, user, code=code)).status_code == 200
    assert (await _google_signin(client, google, user, code=code)).status_code == 401


async def test_a_recovery_code_works_once_at_the_door(client, db, make_user, google):
    user = await _staff(make_user, db)
    _, codes = await mfa.enrol(db, user, confirmed=True)

    assert (
        await _google_signin(client, google, user, code=codes[0])
    ).status_code == 200
    assert (
        await _google_signin(client, google, user, code=codes[0])
    ).status_code == 401


# ------------------------------------------------------------ the window


async def test_grace_lets_an_unenrolled_account_in(client, db, make_user, google):
    user = await _staff(make_user, db, grace=datetime.now(UTC) + timedelta(days=3))

    r = await _google_signin(client, google, user)
    assert r.status_code == 200, r.text


async def test_an_expired_window_shuts_it_out(client, db, make_user, google):
    """One second past the deadline is past the deadline."""
    user = await _staff(make_user, db, grace=datetime.now(UTC) - timedelta(seconds=1))

    r = await _google_signin(client, google, user)
    assert r.status_code == 403
    assert "ultraadmin" in r.json()["detail"].lower()


async def test_no_window_at_all_is_refused(client, db, make_user, google):
    """⚠️ NULL IS NOT A WINDOW — the strict reading, which a migration cannot
    accidentally loosen."""
    user = await _staff(make_user, db)

    assert (await _google_signin(client, google, user)).status_code == 403


async def test_grace_is_ignored_once_enrolled(client, db, make_user, google):
    """⚠️ ENROLMENT BEATS GRACE, ALWAYS.

    Otherwise somebody who lost their phone waits for a window instead of using
    a recovery code, and the second factor is optional in practice while looking
    mandatory in the code.
    """
    user = await _staff(make_user, db, grace=datetime.now(UTC) + timedelta(days=30))
    await mfa.enrol(db, user, confirmed=True)

    assert (await _google_signin(client, google, user)).status_code == 428


async def test_an_unconfirmed_enrolment_still_counts_as_unenrolled(
    client, db, make_user, google
):
    """A half-scanned QR must not lock somebody out of their own window."""
    user = await _staff(make_user, db, grace=datetime.now(UTC) + timedelta(days=3))
    await mfa.enrol(db, user)  # no `confirmed=True`

    assert (await _google_signin(client, google, user)).status_code == 200


# ------------------------------------------------------------- who it hits


async def test_owners_are_untouched(client, db, make_user, google):
    """Owners sign in with a WhatsApp one-time code and have no Google
    identity — Google sign-in must refuse them by ROLE, not by MFA, or the
    message would be wrong."""
    await make_user("kitchen", role=UserRole.owner)

    google.email = "kitchen@nokvo.org"
    r = await client.post("/api/auth/google", json={"code": "c"})
    assert r.status_code == 403
    assert "staff" in r.json()["detail"].lower()


async def test_ultraadmin_is_gated_too(client, db, make_user, google):
    user = await _staff(make_user, db, name="boss", role=UserRole.ultraadmin)
    await mfa.enrol(db, user, confirmed=True)

    assert (await _google_signin(client, google, user)).status_code == 428


# ------------------------------------------------------------- the budget


async def test_code_attempts_are_limited_per_account(client, db, make_user, google):
    """⚠️ PER ACCOUNT, NOT PER ADDRESS.

    Six digits is a million guesses and an IP is free to rotate, so budgeting
    per address would leave the code space effectively open.
    """
    user = await _staff(make_user, db)
    await mfa.enrol(db, user, confirmed=True)

    google.subject = user.google_sub
    google.email = user.google_email
    pending = (
        await client.post("/api/auth/google", json={"code": "c"})
    ).json()["pending"]

    attempts = [
        await client.post(
            "/api/auth/google/mfa", json={"pending": pending, "code": "000000"}
        )
        for _ in range(12)
    ]
    statuses = [r.status_code for r in attempts]
    assert 429 in statuses, statuses

    # And it is the ACCOUNT that ran out, not the client: a different account
    # from the same client still gets its own budget.
    other = await _staff(make_user, db, name="other")
    await mfa.enrol(db, other, confirmed=True)
    result = await _google_signin(client, google, other, code="000000")
    assert result.status_code == 401


# --------------------------------------------------------- web enrolment
#
# These sign in with `sign_in(client, user)` directly rather than through
# Google — the routes under test are the self-service `/api/auth/mfa/*`
# surface, which is unrelated to how the session in front of it was minted.


async def test_a_staff_member_can_enrol_from_the_browser(client, db, make_user, sign_in):
    """⚠️ THE WINDOW WOULD BE USELESS WITHOUT THIS. A banner saying "enrol now"
    that points at a terminal command is not a route out of anything."""
    user = await _staff(make_user, db, grace=datetime.now(UTC) + timedelta(days=3))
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
    user = await _staff(make_user, db, grace=datetime.now(UTC) + timedelta(days=30))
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
