"""Facebook Login for the console.

WHAT THESE TESTS ARE REALLY FOR. Signing in is the one place where a mistake
does not degrade a feature, it hands somebody an account — so the cases that
matter most here are the ones where the flow SUCCEEDS at Meta and must still be
refused, or must land somewhere other than where a careless implementation
would put it:

  * a Facebook account nobody has onboarded, which must not become one,
  * a Facebook display name matching an existing console account,
  * a token minted for a different Meta app,
  * a second sign-in by somebody who already has a row,
  * an unlink that would leave nobody able to sign in at all.

The real `FacebookIdentityProvider` runs against `conftest.py`'s `graph`
fixture rather than being replaced by a fake, for the reason recorded there:
the thing most likely to be wrong is request construction, and a mock asserting
on recorded kwargs would pass through every version of getting it wrong.
"""

from __future__ import annotations

import pytest

from app.core.config import settings
from app.models import User, UserRole

pytestmark = pytest.mark.asyncio


async def sign_in_with_facebook(client, code: str = "login-code"):
    return await client.post("/api/auth/facebook", json={"code": code})


# ----------------------------------------------------------------- the config


async def test_config_is_served_not_baked_in(client, graph):
    graph.happy()
    body = (await client.get("/api/auth/facebook/config")).json()

    assert body["app_id"] == settings.whatsapp_app_id
    assert body["ready"] is True
    # Identity only. A login button that asked for business permissions would
    # be Embedded Signup wearing a disguise.
    assert body["scope"] == "public_profile"


async def test_config_is_reachable_without_signing_in(client, graph):
    """The page that needs it is the one nobody has signed into yet."""
    graph.happy()
    assert (await client.get("/api/auth/facebook/config")).status_code == 200


async def test_config_reports_not_ready_when_unset(client, graph, monkeypatch):
    graph.happy()
    monkeypatch.setattr(settings, "whatsapp_app_secret", "")

    assert (await client.get("/api/auth/facebook/config")).json()["ready"] is False


async def test_signing_in_with_no_credentials_configured_is_503(
    client, graph, monkeypatch
):
    graph.happy()
    monkeypatch.setattr(settings, "whatsapp_app_id", "")

    response = await sign_in_with_facebook(client)

    assert response.status_code == 503
    assert "isn't available" in response.json()["detail"]


# ---------------------------------------------------- signing in finds, never makes
#
# THE RULE THIS SECTION EXISTS FOR. Facebook sign-in used to create an
# unattached account for any unrecognised id, on the reasoning that
# `/api/auth/signup` was open anyway. Signup is gone, restaurants are created
# by Embedded Signup, and re-adding creation here would reinstate an open
# account-minting endpoint through a different door.


async def test_an_unknown_facebook_account_cannot_sign_in(client, graph, db):
    graph.happy()

    response = await sign_in_with_facebook(client)

    assert response.status_code == 403
    assert (await db.execute(User.__table__.select())).all() == [], (
        "Facebook sign-in created an account — restaurants are created by "
        "Embedded Signup, and nothing else may mint a console account"
    )


async def test_the_refusal_does_not_name_an_account(client, graph, make_user):
    """It says this Facebook account is unlinked, and stops there."""
    await make_user("paradise")
    graph.happy()

    detail = (await sign_in_with_facebook(client)).json()["detail"]

    assert "paradise" not in detail
    assert "rep" in detail.lower()


async def test_a_known_facebook_account_signs_in(client, graph, make_user, restaurant):
    owner = await make_user(
        "paradise",
        facebook_user_id="fb-user-1",
        restaurant=restaurant,
    )
    graph.happy()

    response = await sign_in_with_facebook(client)

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == owner.id
    # The whole point: they land in their own restaurant's console.
    assert body["restaurant_id"] == restaurant.id
    assert body["facebook_linked"] is True


async def test_the_session_cookie_is_set(client, graph, make_user):
    await make_user("paradise", facebook_user_id="fb-user-1")
    graph.happy()

    await sign_in_with_facebook(client)

    # The cookie the browser would now hold, proven by using it.
    assert (await client.get("/api/auth/me")).status_code == 200


async def test_signing_in_twice_returns_the_same_account(client, graph, make_user, db):
    owner = await make_user("paradise", facebook_user_id="fb-user-1")
    graph.happy()

    first = (await sign_in_with_facebook(client)).json()
    second = (await sign_in_with_facebook(client, code="another-code")).json()

    assert first["id"] == second["id"] == owner.id
    assert len((await db.execute(User.__table__.select())).all()) == 1


# ------------------------------------------------- the takeover cases
#
# The whole reason `_account_for` matches on the id and only the id.


async def test_a_facebook_name_never_adopts_an_existing_account(
    client, graph, make_user, db
):
    """Anyone can call themselves "nokvo-staff" on Facebook. Nobody can BE it.

    The match is on `facebook_user_id` alone, so a display name identical to a
    superadmin's console name buys nothing — the sign-in is refused like any
    other unlinked identity, and the impersonated account is untouched.
    """
    victim = await make_user("nokvo-staff", role=UserRole.superadmin)
    graph.happy()
    graph.fb_name = "nokvo-staff"

    assert (await sign_in_with_facebook(client)).status_code == 403

    await db.refresh(victim)
    assert victim.facebook_user_id is None
    assert victim.role is UserRole.superadmin


async def test_a_token_minted_for_another_app_is_refused(client, graph, db):
    graph.happy()
    graph.token_app_id = "999999999999999"

    response = await sign_in_with_facebook(client)

    assert response.status_code == 401
    assert (await db.execute(User.__table__.select())).all() == []


async def test_a_token_meta_calls_invalid_is_refused(client, graph, db):
    import httpx

    graph.happy()
    handler = graph.handler

    def refuse(request: httpx.Request) -> httpx.Response:
        if "debug_token" in str(request.url):
            return httpx.Response(200, json={"data": {"is_valid": False}})
        return handler(request)

    graph.respond(refuse)

    assert (await sign_in_with_facebook(client)).status_code == 401
    assert (await db.execute(User.__table__.select())).all() == []


async def test_a_token_with_no_user_behind_it_is_refused(client, graph, db):
    """An app or system-user token authorises things; it is not a person."""
    graph.happy()
    graph.fb_user_id = ""

    assert (await sign_in_with_facebook(client)).status_code == 401
    assert (await db.execute(User.__table__.select())).all() == []


async def test_a_me_naming_somebody_else_is_refused(client, graph, db):
    import httpx

    graph.happy()
    handler = graph.handler

    def disagree(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/me"):
            return httpx.Response(200, json={"id": "somebody-else", "name": "Mallory"})
        return handler(request)

    graph.respond(disagree)

    assert (await sign_in_with_facebook(client)).status_code == 401
    assert (await db.execute(User.__table__.select())).all() == []


async def test_a_refused_code_says_try_again_without_naming_the_leg(client, graph):
    import httpx

    graph.respond(
        lambda request: httpx.Response(
            400, json={"error": {"message": "This authorization code has been used."}}
        )
    )

    response = await sign_in_with_facebook(client)

    assert response.status_code == 401
    # Meta's wording goes to the log, not to a page anyone can reach.
    assert "authorization code" not in response.json()["detail"]


async def test_graph_being_unreachable_is_502_not_401(client, graph):
    import httpx

    def die(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no route to host")

    graph.respond(die)

    assert (await sign_in_with_facebook(client)).status_code == 502


# ---------------------------------------------------------------- role safety
#
# README §76. LINKING AND UNLINKING ARE GONE — `POST`/`DELETE
# /api/auth/facebook/link` and `PUT /api/auth/password` do not exist any
# more, so there is nothing here for an owner or a staff member to manage.
# What remains is the invariant those routes existed to protect from the
# other side: Facebook is identity only, and it never grants a role or a
# session to staff.


async def test_a_staff_account_cannot_sign_in_through_facebook(
    client, graph, make_user, db
):
    """README §74: this route once minted a session for ANY linked account
    with no MFA gate at all. Staff sign in with Google now — Facebook refuses
    them regardless of whether `facebook_user_id` is set, and the refusal
    moves nothing about the account."""
    staff = await make_user(
        "rep", role=UserRole.superadmin, facebook_user_id="fb-user-1"
    )
    graph.happy()

    response = await sign_in_with_facebook(client)

    assert response.status_code == 403
    assert "Google" in response.json()["detail"]
    await db.refresh(staff)
    assert staff.role is UserRole.superadmin


async def test_an_owner_can_still_read_their_own_account(client, make_user, sign_in):
    """Nothing to manage does not mean nothing to see — `/account` still
    renders."""
    sign_in(client, await make_user("paradise", facebook_user_id="fb-user-1"))

    response = await client.get("/api/auth/me")

    assert response.status_code == 200
    assert response.json()["facebook_linked"] is True
