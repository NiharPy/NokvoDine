"""Google sign-in for NOKVO staff.

README §74. Same reason `test_facebook_login.py` exists: signing in is the
one place a mistake does not degrade a feature, it hands somebody an account.
The cases that matter most are the ones where the flow SUCCEEDS at Google and
must still be refused, or must land somewhere other than a careless
implementation would put it:

  * a Google account nobody provisioned, which must not become one,
  * an id_token minted for a different OAuth client,
  * an email whose row is already bound to a DIFFERENT subject — the
    reassigned-Workspace-address case §74 was written to close,
  * a restaurant owner, who has no business anywhere on this path,
  * a second factor that cannot ride the same request the identity did,
    because the authorization code is already spent by the time somebody
    reaches for their phone.

The real `GoogleIdentityProvider` runs against `conftest.py`'s `google`
fixture rather than a fake — the same reasoning `test_facebook_login.py`
gives for `graph`, and the reason `google.id_token()` mints a REAL signed
JWT rather than a payload dict.
"""

from __future__ import annotations

import time

import pyotp
import pytest

from app.core import mfa
from app.core.security import read_mfa_pending_token, read_session_token
from app.models import User, UserRole

pytestmark = pytest.mark.asyncio


@pytest.fixture(autouse=True)
def _fresh_attempt_budget():
    """Same reason `test_mfa_gate.py` resets this: the limiter is
    process-global and each test's database restarts user ids at 1."""
    from app.api.auth import _MFA_ATTEMPTS

    _MFA_ATTEMPTS.reset()
    yield
    _MFA_ATTEMPTS.reset()


async def _staff(make_user, email="rep@nokvo.org", role=UserRole.superadmin, sub=None):
    user = await make_user("rep", role=role)
    user.google_email = email
    user.google_sub = sub
    return user


def _open_grace(user) -> None:
    """This test is not ABOUT the MFA gate — `mfa.gate` refuses an unenrolled
    staff account outright without one, and `_staff` leaves the window
    unopened by default so tests that ARE about the gate stay honest."""
    from datetime import UTC, datetime, timedelta

    user.mfa_grace_ends_at = datetime.now(UTC) + timedelta(days=1)


def _code(secret: str) -> str:
    return pyotp.TOTP(secret, interval=mfa.STEP_SECONDS).at(int(time.time()))


async def sign_in_with_google(client, code: str = "login-code"):
    return await client.post("/api/auth/google", json={"code": code})


# ----------------------------------------------------------------- the config


async def test_config_is_served_not_baked_in(client, google):
    body = (await client.get("/api/auth/google/config")).json()

    assert body["client_id"] == google.aud
    assert body["ready"] is True
    assert "openid" in body["scope"]
    # README §76. No `staff_google_only` any more — Google is the only door,
    # not a flag-gated one, so there is nothing left for the config to report.
    assert "staff_google_only" not in body


async def test_config_is_reachable_without_signing_in(client, google):
    assert (await client.get("/api/auth/google/config")).status_code == 200


# ------------------------------------------------------------- provisioning


async def test_an_unknown_email_is_refused_and_creates_no_row(client, google, db):
    google.email = "stranger@example.com"

    response = await sign_in_with_google(client)

    assert response.status_code == 403
    assert (await db.scalar(User.__table__.select())) is None


async def test_first_sign_in_binds_the_subject(client, db, make_user, google):
    user = await _staff(make_user, email="rep@nokvo.org")
    _open_grace(user)
    await db.commit()
    google.subject = "sub-first"
    google.email = "rep@nokvo.org"

    response = await sign_in_with_google(client)

    assert response.status_code == 200, response.text
    await db.refresh(user)
    assert user.google_sub == "sub-first"


async def test_a_later_sign_in_matches_the_subject_even_if_the_email_moved(
    client, db, make_user, google
):
    """The email provisions ONCE. After the subject is bound, sign-in never
    consults `google_email` again — see `_google_account_for`."""
    user = await _staff(make_user, email="rep@nokvo.org", sub="sub-stable")
    _open_grace(user)
    await db.commit()
    google.subject = "sub-stable"
    google.email = "a-totally-different-address@nokvo.org"

    response = await sign_in_with_google(client)

    assert response.status_code == 200, response.text
    assert response.json()["id"] == user.id


async def test_an_email_already_bound_to_a_different_subject_is_refused(
    client, db, make_user, google
):
    """⚠️ THE TAKEOVER THIS EXISTS TO PREVENT. A Workspace address reassigned
    to a new hire must not inherit the previous holder's console access —
    rebinding is `python -m app.promote`, deliberately out of band."""
    await _staff(make_user, email="rep@nokvo.org", sub="original-owner-sub")
    await db.commit()
    google.subject = "a-new-persons-sub"
    google.email = "rep@nokvo.org"

    response = await sign_in_with_google(client)

    assert response.status_code == 403


async def test_the_refusal_does_not_say_whether_an_account_exists(
    client, db, make_user, google
):
    """Same sentence whether nothing matched, or something matched but was
    not staff — `_account_for`'s own reasoning for Facebook, applied here."""
    google.email = "nobody@nowhere.example"
    unknown = await sign_in_with_google(client)

    owner = await make_user("kitchen", role=UserRole.owner)
    owner.google_email = "owner@nokvo.org"
    await db.commit()
    google.email = "owner@nokvo.org"
    not_staff = await sign_in_with_google(client)

    assert unknown.status_code == not_staff.status_code == 403
    assert unknown.json()["detail"] == not_staff.json()["detail"]


async def test_an_owner_is_refused_even_with_a_bound_subject(
    client, db, make_user, google
):
    owner = await make_user("kitchen", role=UserRole.owner)
    owner.google_email = "owner@nokvo.org"
    owner.google_sub = "owner-sub"
    await db.commit()
    google.subject = "owner-sub"
    google.email = "owner@nokvo.org"

    response = await sign_in_with_google(client)

    assert response.status_code == 403


# ------------------------------------------------------------- the id_token


async def test_email_not_verified_is_refused(client, db, make_user, google):
    await _staff(make_user, email="rep@nokvo.org")
    await db.commit()
    google.email = "rep@nokvo.org"
    google.email_verified = False

    assert (await sign_in_with_google(client)).status_code == 401


async def test_a_token_for_a_different_client_is_refused(client, db, make_user, google):
    await _staff(make_user, email="rep@nokvo.org")
    await db.commit()
    google.email = "rep@nokvo.org"
    google.aud = "somebody-elses-client-id"

    assert (await sign_in_with_google(client)).status_code == 401


async def test_an_expired_token_is_refused(client, db, make_user, google):
    await _staff(make_user, email="rep@nokvo.org")
    await db.commit()
    google.email = "rep@nokvo.org"
    google.exp_delta = -60

    assert (await sign_in_with_google(client)).status_code == 401


async def test_a_key_absent_from_the_jwks_is_refused(client, db, make_user, google):
    await _staff(make_user, email="rep@nokvo.org")
    await db.commit()
    google.email = "rep@nokvo.org"
    google.publish_key = False

    assert (await sign_in_with_google(client)).status_code == 401


async def test_google_unreachable_at_the_token_endpoint_is_a_502(
    client, db, make_user, google
):
    await _staff(make_user, email="rep@nokvo.org")
    await db.commit()
    google.email = "rep@nokvo.org"
    google.token_status = 500

    assert (await sign_in_with_google(client)).status_code == 502


async def test_not_configured_is_a_503(client, db, make_user, monkeypatch):
    """No `google` fixture here — `settings.google_client_id`/`_secret` are
    genuinely unset, which is the state this asserts against."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "google_client_id", "")
    monkeypatch.setattr(settings, "google_client_secret", "")

    assert (await sign_in_with_google(client)).status_code == 503


# -------------------------------------------------------------- the cookie


async def test_a_staff_account_with_no_mfa_requirement_state_signs_in_at_once(
    client, db, make_user, google
):
    """Not enrolled, no grace window — `Gate.blocked` — must NOT reach here;
    this pins the opposite: an account mid-grace signs in with one request."""
    from datetime import UTC, datetime, timedelta

    user = await _staff(make_user, email="rep@nokvo.org")
    user.mfa_grace_ends_at = datetime.now(UTC) + timedelta(days=1)
    await db.commit()
    google.email = "rep@nokvo.org"

    response = await sign_in_with_google(client)

    assert response.status_code == 200
    assert response.cookies.get("nokvo_session") is not None


async def test_unenrolled_with_no_grace_window_is_blocked(
    client, db, make_user, google
):
    user = await _staff(make_user, email="rep@nokvo.org")
    user.mfa_grace_ends_at = None
    await db.commit()
    google.email = "rep@nokvo.org"

    response = await sign_in_with_google(client)

    assert response.status_code == 403
    assert "ultraadmin" in response.json()["detail"].lower()


# ---------------------------------------------------- the pending-token step


async def _enrolled(make_user, db, email="rep@nokvo.org"):
    user = await _staff(make_user, email=email)
    await db.commit()
    secret, _codes = await mfa.enrol(db, user, confirmed=True)
    return user, secret


async def test_an_enrolled_account_gets_428_and_a_pending_token_no_cookie(
    client, db, make_user, google
):
    user, _secret = await _enrolled(make_user, db)
    google.email = user.google_email

    response = await sign_in_with_google(client)

    assert response.status_code == 428, response.text
    assert response.cookies.get("nokvo_session") is None
    pending = response.json()["pending"]
    assert read_mfa_pending_token(pending) == user.id


async def test_the_pending_token_then_buys_a_session_with_the_right_code(
    client, db, make_user, google
):
    user, secret = await _enrolled(make_user, db)
    google.email = user.google_email
    pending = (await sign_in_with_google(client)).json()["pending"]

    response = await client.post(
        "/api/auth/google/mfa", json={"pending": pending, "code": _code(secret)}
    )

    assert response.status_code == 200, response.text
    assert response.json()["id"] == user.id
    assert response.cookies.get("nokvo_session") is not None


async def test_the_pending_token_is_rejected_when_presented_as_the_session_cookie(
    client, db, make_user, google
):
    """⚠️ THE WHOLE REASON THE TOKEN OMITS `sub`. `read_session_token` reads
    `payload["sub"]` inside a `try` that catches `KeyError` — a pending token,
    which carries `uid` instead, is refused BY CONSTRUCTION."""
    user, _secret = await _enrolled(make_user, db)
    google.email = user.google_email
    pending = (await sign_in_with_google(client)).json()["pending"]

    assert read_session_token(pending) is None

    client.cookies.set("nokvo_session", pending)
    response = await client.get("/api/auth/me")
    assert response.status_code == 401


async def test_a_real_session_cannot_be_used_as_a_pending_token(
    client, db, make_user, google, sign_in
):
    """The reverse direction: `read_mfa_pending_token` requires the `aud`
    claim a real session token never carries."""
    user, secret = await _enrolled(make_user, db)
    sign_in(client, user)
    session_cookie = client.cookies.get("nokvo_session")

    response = await client.post(
        "/api/auth/google/mfa",
        json={"pending": session_cookie, "code": _code(secret)},
    )
    assert response.status_code == 401


async def test_an_expired_pending_token_is_refused(client, db, make_user, google):
    import app.core.security as security

    user, secret = await _enrolled(make_user, db)
    google.email = user.google_email

    original_ttl = security.MFA_PENDING_TTL
    security.MFA_PENDING_TTL = security.timedelta(seconds=-1)
    try:
        pending = security.create_mfa_pending_token(user.id)
    finally:
        security.MFA_PENDING_TTL = original_ttl

    response = await client.post(
        "/api/auth/google/mfa", json={"pending": pending, "code": _code(secret)}
    )
    assert response.status_code == 401


async def test_a_wrong_code_is_401(client, db, make_user, google):
    user, _secret = await _enrolled(make_user, db)
    google.email = user.google_email
    pending = (await sign_in_with_google(client)).json()["pending"]

    response = await client.post(
        "/api/auth/google/mfa", json={"pending": pending, "code": "000000"}
    )
    assert response.status_code == 401


async def test_eleven_wrong_codes_reach_the_rate_limit(client, db, make_user, google):
    user, _secret = await _enrolled(make_user, db)
    google.email = user.google_email
    pending = (await sign_in_with_google(client)).json()["pending"]

    statuses = []
    for _ in range(11):
        r = await client.post(
            "/api/auth/google/mfa", json={"pending": pending, "code": "000000"}
        )
        statuses.append(r.status_code)

    assert 429 in statuses


async def test_a_pending_token_for_a_deleted_account_is_refused(
    client, db, make_user, google
):
    user, secret = await _enrolled(make_user, db)
    google.email = user.google_email
    pending = (await sign_in_with_google(client)).json()["pending"]

    await db.delete(user)
    await db.commit()

    response = await client.post(
        "/api/auth/google/mfa", json={"pending": pending, "code": _code(secret)}
    )
    assert response.status_code == 401
