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
from app.core.security import hash_password, verify_password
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
        password_hash=None,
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
    assert body["has_password"] is False


async def test_the_session_cookie_is_set(client, graph, make_user):
    await make_user("paradise", password_hash=None, facebook_user_id="fb-user-1")
    graph.happy()

    await sign_in_with_facebook(client)

    # The cookie the browser would now hold, proven by using it.
    assert (await client.get("/api/auth/me")).status_code == 200


async def test_signing_in_twice_returns_the_same_account(client, graph, make_user, db):
    owner = await make_user("paradise", password_hash=None, facebook_user_id="fb-user-1")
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


async def test_facebook_never_grants_a_role(client, graph, make_user, db, sign_in):
    """Linking leaves `role` exactly where `app.promote` left it."""
    staff = await make_user("rep", role=UserRole.superadmin)
    graph.happy()
    sign_in(client, staff)

    await client.post("/api/auth/facebook/link", json={"code": "c"})

    await db.refresh(staff)
    assert staff.role is UserRole.superadmin


async def test_a_linked_staff_account_still_cannot_sign_in_through_facebook(
    client, graph, make_user, sign_in
):
    """README §74: this route minted a session for ANY linked account with no
    MFA gate at all — `_require_second_factor` had exactly one other call
    site. Linking (above) still works; signing IN through the button does not,
    for staff, regardless of how well-linked the account is."""
    staff = await make_user("rep", role=UserRole.superadmin)
    graph.happy()
    sign_in(client, staff)
    await client.post("/api/auth/facebook/link", json={"code": "c"})

    client.cookies.clear()
    response = await sign_in_with_facebook(client)

    assert response.status_code == 403
    assert "Google" in response.json()["detail"]


# --------------------------------------------------------------------- linking


async def test_linking_attaches_to_the_signed_in_account(
    client, graph, make_user, sign_in, db
):
    user = await make_user("harish", role=UserRole.superadmin)
    graph.happy()
    sign_in(client, user)

    response = await client.post("/api/auth/facebook/link", json={"code": "c"})

    assert response.status_code == 200
    assert response.json()["facebook_linked"] is True
    await db.refresh(user)
    assert user.facebook_user_id == graph.fb_user_id


async def test_linking_twice_is_not_an_error(client, graph, make_user, sign_in):
    user = await make_user("harish", role=UserRole.superadmin)
    graph.happy()
    sign_in(client, user)

    await client.post("/api/auth/facebook/link", json={"code": "c"})
    again = await client.post("/api/auth/facebook/link", json={"code": "c2"})

    assert again.status_code == 200


async def test_linking_a_facebook_account_someone_else_holds_is_409(
    client, graph, make_user, sign_in, db
):
    await make_user("first", facebook_user_id="fb-user-1")
    second = await make_user("second", role=UserRole.superadmin)
    graph.happy()
    sign_in(client, second)

    response = await client.post("/api/auth/facebook/link", json={"code": "c"})

    assert response.status_code == 409
    # The account that holds it is deliberately not named.
    assert "first" not in response.json()["detail"]
    await db.refresh(second)
    assert second.facebook_user_id is None


async def test_linking_a_second_facebook_account_is_409(
    client, graph, make_user, sign_in
):
    user = await make_user(
        "harish", role=UserRole.superadmin, facebook_user_id="fb-user-0"
    )
    graph.happy()
    sign_in(client, user)

    response = await client.post("/api/auth/facebook/link", json={"code": "c"})

    assert response.status_code == 409
    assert "Unlink" in response.json()["detail"]


async def test_anonymous_cannot_link(client, graph):
    graph.happy()
    assert (
        await client.post("/api/auth/facebook/link", json={"code": "c"})
    ).status_code == 401


# ------------------------------------------------------------------ unlinking


async def test_unlinking_leaves_the_password_account(
    client, graph, make_user, sign_in, db
):
    user = await make_user(
        "harish",
        role=UserRole.superadmin,
        password_hash=hash_password("a-real-password"),
        facebook_user_id="fb-user-1",
    )
    sign_in(client, user)

    response = await client.delete("/api/auth/facebook/link")

    assert response.status_code == 200
    assert response.json()["facebook_linked"] is False
    await db.refresh(user)
    assert user.facebook_user_id is None


async def test_unlinking_the_only_way_in_is_refused(client, make_user, sign_in, db):
    """The lockout this guard exists for: no password, and Facebook removed."""
    user = await make_user(
        "fb.only", role=UserRole.superadmin,
        password_hash=None, facebook_user_id="fb-user-1",
    )
    sign_in(client, user)

    response = await client.delete("/api/auth/facebook/link")

    assert response.status_code == 409
    assert "Set a password first" in response.json()["detail"]
    await db.refresh(user)
    assert user.facebook_user_id == "fb-user-1"


async def test_unlinking_when_nothing_is_linked_is_409(client, make_user, sign_in):
    sign_in(client, await make_user("harish", role=UserRole.superadmin))
    assert (await client.delete("/api/auth/facebook/link")).status_code == 409


async def test_anonymous_cannot_unlink(client):
    assert (await client.delete("/api/auth/facebook/link")).status_code == 401


# ------------------------------------------- the hole a nullable hash opened


async def test_the_timing_dummy_is_not_a_password():
    """`verify_password` must refuse a null hash, not fall back to its dummy.

    The dummy's plaintext is written in `app/core/security.py`, in a public
    repository. Before this was fixed, a null `password_hash` — which every
    Facebook-only account now has — would have accepted it.
    """
    assert verify_password("nokvo-timing-equalizer", None) is False


async def test_a_facebook_only_account_cannot_be_signed_into_by_password(
    client, graph, make_user
):
    """401, not 403 — it fails at VERIFICATION, before the role rule is reached.

    That ordering is the point. A staff account with a null hash must be just
    as unopenable by the dummy's plaintext as an owner's, and asserting 401
    here proves the refusal comes from `verify_password` rather than from the
    owners-use-Facebook rule that would mask it.
    """
    await make_user(
        "fb.only", role=UserRole.superadmin,
        password_hash=None, facebook_user_id="fb-user-1",
    )

    response = await client.post(
        "/api/auth/login", json={"name": "fb.only", "password": "nokvo-timing-equalizer"}
    )

    assert response.status_code == 401


async def test_password_login_still_works_for_staff(client, db, make_user):
    """Owners are refused by role (`test_auth_role.py`); staff are not.

    The grace window stands in for a second factor here — see
    `tests/api/test_mfa_gate.py`, which is where MFA itself is pinned. Without
    it a staff account with no enrolment is refused, which is correct and is
    not what this test is about.
    """
    from datetime import UTC, datetime, timedelta

    user = await make_user(
        "harish", role=UserRole.superadmin,
        password_hash=hash_password("correct horse"),
    )
    user.mfa_grace_ends_at = datetime.now(UTC) + timedelta(days=7)
    await db.commit()

    response = await client.post(
        "/api/auth/login", json={"name": "harish", "password": "correct horse"}
    )

    assert response.status_code == 200
    assert response.json()["has_password"] is True


# ------------------------------------------------------- setting a password
#
# The other half of the unlink refusal: it tells people to set a password
# first, so there has to be somewhere to do that.


async def test_a_facebook_only_account_can_set_a_password_then_unlink(
    client, make_user, sign_in, db
):
    user = await make_user(
        "fb.only", role=UserRole.superadmin,
        password_hash=None, facebook_user_id="fb-user-1",
    )
    sign_in(client, user)

    setting = await client.put(
        "/api/auth/password", json={"new_password": "a-real-password"}
    )
    assert setting.status_code == 200
    assert setting.json()["has_password"] is True

    # The refusal lifts, which is the whole point of the endpoint existing.
    assert (await client.delete("/api/auth/facebook/link")).status_code == 200

    await db.refresh(user)
    assert user.facebook_user_id is None
    assert verify_password("a-real-password", user.password_hash)


async def test_changing_an_existing_password_needs_the_current_one(
    client, make_user, sign_in, db
):
    """A borrowed cookie expires. A changed password locks the owner out."""
    user = await make_user(
        "harish", role=UserRole.superadmin,
        password_hash=hash_password("old-password"),
    )
    sign_in(client, user)

    response = await client.put("/api/auth/password", json={"new_password": "new-one!!"})

    assert response.status_code == 400
    await db.refresh(user)
    assert verify_password("old-password", user.password_hash)


async def test_a_wrong_current_password_is_refused(client, make_user, sign_in, db):
    user = await make_user(
        "harish", role=UserRole.superadmin,
        password_hash=hash_password("old-password"),
    )
    sign_in(client, user)

    response = await client.put(
        "/api/auth/password",
        json={"current_password": "guessing", "new_password": "new-one!!"},
    )

    assert response.status_code == 401
    await db.refresh(user)
    assert verify_password("old-password", user.password_hash)


async def test_the_right_current_password_changes_it(client, make_user, sign_in, db):
    user = await make_user(
        "harish", role=UserRole.superadmin,
        password_hash=hash_password("old-password"),
    )
    sign_in(client, user)

    response = await client.put(
        "/api/auth/password",
        json={"current_password": "old-password", "new_password": "new-password"},
    )

    assert response.status_code == 200
    await db.refresh(user)
    assert verify_password("new-password", user.password_hash)
    assert not verify_password("old-password", user.password_hash)


async def test_a_short_password_is_refused(client, make_user, sign_in):
    sign_in(client, await make_user(
        "fb.only", role=UserRole.superadmin, password_hash=None
    ))
    response = await client.put("/api/auth/password", json={"new_password": "short"})
    assert response.status_code == 422


async def test_anonymous_cannot_set_a_password(client):
    response = await client.put("/api/auth/password", json={"new_password": "whatever1"})
    assert response.status_code == 401


# ------------------------------------------------- owners manage nothing here
#
# The lockout this closes: an owner allowed to set a password would hold a
# credential `login` refuses, and could then unlink Facebook — `unlink` only
# checks that *a* password exists — leaving an account with no usable proof at
# all. The rule is drawn at who may manage an account, not at each operation.


@pytest.mark.parametrize(
    "method,path,body",
    [
        ("put", "/api/auth/password", {"new_password": "a-real-password"}),
        ("post", "/api/auth/facebook/link", {"code": "c"}),
        ("delete", "/api/auth/facebook/link", None),
    ],
)
async def test_an_owner_cannot_manage_their_own_credentials(
    client, graph, make_user, sign_in, db, method, path, body
):
    graph.happy()
    owner = await make_user(
        "paradise", password_hash=None, facebook_user_id="fb-user-1"
    )
    sign_in(client, owner)

    call = getattr(client, method)
    response = await (call(path, json=body) if body else call(path))

    assert response.status_code == 403
    # And nothing moved: still no password, still linked, still able to sign in.
    await db.refresh(owner)
    assert owner.password_hash is None
    assert owner.facebook_user_id == "fb-user-1"


async def test_an_owner_can_still_read_their_own_account(client, make_user, sign_in):
    """Refused management is not refused visibility — `/account` still renders."""
    sign_in(client, await make_user("paradise", password_hash=None,
                                    facebook_user_id="fb-user-1"))

    response = await client.get("/api/auth/me")

    assert response.status_code == 200
    assert response.json()["facebook_linked"] is True
