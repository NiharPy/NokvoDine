"""Roles, and the hole that was closed on 2026-08-26.

THE VULNERABILITY THESE TESTS WERE WRITTEN FOR. `_sole_restaurant_id()`
attached every anonymous signup to the only restaurant whenever exactly one
existed, so on a single-tenant deployment a stranger who knew the hostname
received a working session for a real restaurant — its orders and every diner's
phone number, its menu and prices, its WhatsApp connection.

The fix was twenty lines. It went undetected because **nothing tested it**:
deleting `_sole_restaurant_id` broke not one of the 1,215 tests then in the
suite. That is why this file exists at the HTTP layer rather than one more
service-level assertion.

THE ROUTE IT GUARDED IS NOW GONE. `POST /api/auth/signup` was deleted on
2026-08-27: owners sign in with Facebook and their account is created by
Embedded Signup, staff are minted by `python -m app.promote --create`. The
tests below were rewritten rather than deleted, because "that endpoint no
longer exists" is a much stronger guarantee than "that endpoint is careful",
and it is worth a test that says so — the cheapest way to reintroduce the 2026
hole is to add a convenient signup route back.
"""

from __future__ import annotations

import pytest

from app.core.admin import require_superadmin
from app.models import User, UserRole


# ------------------------------------------------------------------ the hole


async def test_there_is_no_signup_route(client, restaurant, db):
    """THE REGRESSION TEST, in its strongest available form.

    The 2026-08-23 hole needed an unauthenticated endpoint that creates `users`
    rows. There is no longer one, so this asserts the absence rather than the
    care — a route that does not exist cannot be attached to a tenant by a
    later refactor.

    `restaurant` is in the signature deliberately: one restaurant was the
    exploitable case, because `_sole_restaurant_id` returned None past one and
    so could never guess *between* tenants. A signup route reintroduced under
    exactly these conditions is what must fail.
    """
    response = await client.post(
        "/api/auth/signup", json={"name": "attacker", "password": "password123"}
    )

    assert response.status_code == 405 or response.status_code == 404, (
        "an account-creating endpoint is answering at /api/auth/signup — this "
        "is the surface the 2026-08-23 vulnerability needed"
    )
    assert (await db.execute(User.__table__.select())).all() == []


async def test_nothing_unauthenticated_creates_an_account(client, restaurant, db):
    """Belt and braces on the same rule, across the whole auth surface.

    Facebook sign-in is the other unauthenticated route that touches `users`,
    and it must FIND accounts rather than make them. Without this, deleting
    signup would just move the hole one endpoint sideways.
    """
    for method, path, body in (
        ("post", "/api/auth/signup", {"name": "a", "password": "password123"}),
        ("post", "/api/auth/facebook", {"code": "some-code"}),
    ):
        await getattr(client, method)(path, json=body)

    assert (await db.execute(User.__table__.select())).all() == []


# ------------------------------------------------------------------- the role


async def test_an_owner_cannot_sign_in_with_a_password(client, make_user):
    """Restaurants sign in with Facebook or not at all.

    The password here is CORRECT. Refusing a wrong password proves nothing
    about this rule — the interesting case is the account that could have got
    in before the rule existed.
    """
    from app.core.security import hash_password

    await make_user("paradise", password_hash=hash_password("correct horse"))

    response = await client.post(
        "/api/auth/login", json={"name": "paradise", "password": "correct horse"}
    )

    assert response.status_code == 403
    assert "Facebook" in response.json()["detail"]


async def test_staff_still_sign_in_with_a_password(client, db, make_user):
    """The deliberate exception: whoever fixes a broken deployment gets in.

    ⚠️ A PASSWORD IS NO LONGER SUFFICIENT ON ITS OWN, and this test now says so
    by granting the window that makes it sufficient. Staff sign-in takes a
    second factor; an account that has not enrolled yet gets a bounded
    password-only window instead of being locked out, which is the whole reason
    the window exists. The three-way behaviour is pinned in
    `tests/api/test_mfa_gate.py`; this test's job is only to show that the role
    check still admits staff where it refuses owners.
    """
    from datetime import UTC, datetime, timedelta

    from app.core.security import hash_password

    user = await make_user(
        "nokvo-rep",
        role=UserRole.superadmin,
        password_hash=hash_password("correct horse"),
    )
    user.mfa_grace_ends_at = datetime.now(UTC) + timedelta(days=7)
    await db.commit()

    response = await client.post(
        "/api/auth/login", json={"name": "nokvo-rep", "password": "correct horse"}
    )

    assert response.status_code == 200
    assert response.json()["role"] == "superadmin"


async def test_a_wrong_password_is_401_for_staff_and_owner_alike(client, make_user):
    """The role check runs AFTER verification, so it cannot enumerate staff.

    If refusing an owner happened first, a 403-vs-401 split on a wrong password
    would turn the login form into a directory of NOKVO employees.
    """
    from app.core.security import hash_password

    await make_user("paradise", password_hash=hash_password("correct horse"))
    await make_user(
        "nokvo-rep", role=UserRole.superadmin,
        password_hash=hash_password("correct horse"),
    )

    for name in ("paradise", "nokvo-rep"):
        response = await client.post(
            "/api/auth/login", json={"name": name, "password": "wrong"}
        )
        assert response.status_code == 401, name


async def test_me_reports_the_callers_own_role(client, make_user, sign_in):
    user = await make_user("staffer", role=UserRole.superadmin)
    sign_in(client, user)

    response = await client.get("/api/auth/me")

    assert response.status_code == 200
    assert response.json()["role"] == "superadmin"


async def test_an_unsigned_request_gets_401_not_a_role(client):
    assert (await client.get("/api/auth/me")).status_code == 401


# ------------------------------------------------------------- the staff gate


async def test_require_superadmin_refuses_an_owner():
    from fastapi import HTTPException

    owner = User(name="owner", password_hash="x", role=UserRole.owner)

    with pytest.raises(HTTPException) as caught:
        await require_superadmin(owner)

    # 403, not 404: the caller already knows their own role, `/openapi.json`
    # publishes every admin path anyway, and inside an admin route 404 has to
    # keep meaning "no such restaurant". See `app/core/admin.py`.
    assert caught.value.status_code == 403


async def test_require_superadmin_admits_a_superadmin():
    staff = User(name="staff", password_hash="x", role=UserRole.superadmin)
    assert await require_superadmin(staff) is staff


async def test_being_staff_is_not_being_attached_to_a_restaurant():
    """The role grants the admin surface. It never widens the tenant surface.

    A superadmin with no `restaurant_id` must still fail `current_restaurant_id`
    — if that ever starts returning "any restaurant" for staff, every
    tenant-scoped route silently becomes cross-tenant.
    """
    from fastapi import HTTPException

    from app.core.tenancy import current_restaurant_id

    staff = User(name="staff", password_hash="x", role=UserRole.superadmin)
    staff.restaurant_id = None

    with pytest.raises(HTTPException) as caught:
        await current_restaurant_id(staff)
    assert caught.value.status_code == 409
