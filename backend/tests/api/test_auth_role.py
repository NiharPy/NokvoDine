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


async def test_there_is_no_login_route(client, make_user):
    """README §76. THE SECOND DOOR CLOSED ON 2026-09-03, in its strongest
    available form — same shape as `test_there_is_no_signup_route` above.

    There is no password anywhere in this system any more: staff sign in with
    Google and a TOTP code (`tests/api/test_google_login.py`,
    `tests/api/test_mfa_gate.py`), owners with a WhatsApp one-time code
    (`tests/api/test_whatsapp_login.py`). A route that still accepted a name
    and a password would be exactly the surface `_get_by_name` and
    `verify_password` existed to guard, reintroduced by accident.
    """
    await make_user("paradise")

    response = await client.post(
        "/api/auth/login", json={"name": "paradise", "password": "anything"}
    )

    assert response.status_code in (404, 405), (
        "an account-checking endpoint is answering at /api/auth/login — this "
        "is the surface the password door used to occupy"
    )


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

    owner = User(name="owner", role=UserRole.owner)

    with pytest.raises(HTTPException) as caught:
        await require_superadmin(owner)

    # 403, not 404: the caller already knows their own role, `/openapi.json`
    # publishes every admin path anyway, and inside an admin route 404 has to
    # keep meaning "no such restaurant". See `app/core/admin.py`.
    assert caught.value.status_code == 403


async def test_require_superadmin_admits_a_superadmin():
    staff = User(name="staff", role=UserRole.superadmin)
    assert await require_superadmin(staff) is staff


async def test_being_staff_is_not_being_attached_to_a_restaurant():
    """The role grants the admin surface. It never widens the tenant surface.

    A superadmin with no `restaurant_id` must still fail `current_restaurant_id`
    — if that ever starts returning "any restaurant" for staff, every
    tenant-scoped route silently becomes cross-tenant.
    """
    from fastapi import HTTPException

    from app.core.tenancy import current_restaurant_id

    staff = User(name="staff", role=UserRole.superadmin)
    staff.restaurant_id = None

    with pytest.raises(HTTPException) as caught:
        await current_restaurant_id(staff)
    assert caught.value.status_code == 409
