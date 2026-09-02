"""The staff console's restaurant routes.

Two groups. The authorisation tests are table-driven over every route the admin
router exposes, so a route added in six months is covered without anybody
remembering to cover it — which is the failure mode these tests exist to
prevent. The behaviour tests pin the decisions recorded in
`app/schemas/admin.py`: what staff may set, what they may not, and what must
never appear in a response.
"""

from __future__ import annotations

from tests.api.conftest import onboard_body
import pytest

from app.models import Restaurant, UserRole

def _admin_routes() -> list[tuple[str, str]]:
    """Every admin route, read off the router with a concrete id substituted.

    DERIVED, NOT LISTED. A hand-written table goes stale silently — this one
    did, the moment `POST /restaurants` was replaced by `/restaurants/onboard`
    — and a stale table means a new route ships with no authorisation test at
    all. Reading the router means a route added next year is covered without
    anybody remembering to cover it.
    """
    from app.api.admin import router

    cases = []
    for route in router.routes:
        path = route.path.replace("{restaurant_id}", "1")
        for method in sorted(set(route.methods) - {"HEAD", "OPTIONS"}):
            cases.append((method, path))
    return sorted(cases)


ADMIN_ROUTES = _admin_routes()


def _ids(case):
    return f"{case[0]} {case[1]}"


# ---------------------------------------------------------------- who may act


@pytest.mark.parametrize("method,path", ADMIN_ROUTES, ids=_ids)
async def test_anonymous_is_refused(client, method, path):
    response = await client.request(method, path, json={})
    assert response.status_code == 401


@pytest.mark.parametrize("method,path", ADMIN_ROUTES, ids=_ids)
async def test_an_owner_is_refused(client, make_user, sign_in, method, path):
    sign_in(client, await make_user("merchant", role=UserRole.owner))

    response = await client.request(method, path, json={})

    # 403, not 404: `/openapi.json` publishes these paths anyway, and inside an
    # admin route 404 has to keep meaning "no such restaurant".
    assert response.status_code == 403


@pytest.mark.parametrize("method,path", ADMIN_ROUTES, ids=_ids)
async def test_a_superadmin_gets_past_the_gate(
    client, make_user, sign_in, restaurant, method, path
):
    """Past the gate — not necessarily a 200, since bodies may be invalid."""
    sign_in(client, await make_user("staff", role=UserRole.superadmin))

    response = await client.request(method, path, json={"name": "Anything"})

    assert response.status_code not in (401, 403)


async def test_an_owner_attached_to_a_restaurant_is_still_refused(
    client, make_user, sign_in, restaurant
):
    """Owning a restaurant is not being staff. Tenancy is not authorisation."""
    sign_in(client, await make_user("owner", role=UserRole.owner,
                                    restaurant=restaurant))

    assert (await client.get("/api/admin/restaurants")).status_code == 403


# ------------------------------------------------------------------- fixtures


@pytest.fixture
async def staff(client, make_user, sign_in, graph):
    sign_in(client, await make_user("nokvo-staff", role=UserRole.superadmin))
    graph.happy()
    return client


# --------------------------------------------------------------------- create


async def test_create_derives_a_slug_from_the_name(staff):
    response = await staff.post("/api/admin/restaurants/onboard", json=onboard_body(restaurant={"name": "Paradise Biryani Secunderabad"}, code="c"))

    assert response.status_code == 201
    assert response.json()["restaurant"]["slug"] == "paradise-biryani-secunderabad"


async def test_an_explicit_slug_is_kept(staff):
    response = await staff.post("/api/admin/restaurants/onboard", json=onboard_body(restaurant={"name": "Shah Ghouse", "slug": "shah-ghouse-tn"}, code="c"))
    assert response.json()["restaurant"]["slug"] == "shah-ghouse-tn"


async def test_a_duplicate_slug_is_a_409_not_a_500(staff):
    await staff.post("/api/admin/restaurants/onboard", json=onboard_body(restaurant={"name": "Bawarchi"}, code="c"))
    response = await staff.post("/api/admin/restaurants/onboard", json=onboard_body(restaurant={"name": "Bawarchi"}, code="c"))

    assert response.status_code == 409
    assert "bawarchi" in response.json()["detail"]


async def test_is_demo_cannot_be_set_through_the_api(staff):
    """A real restaurant marked demo vanishes from discovery; a demo one marked
    real offers a diner a kitchen that cannot cook. Neither is a staff decision.
    """
    response = await staff.post("/api/admin/restaurants/onboard", json=onboard_body(restaurant={"name": "Real Place", "is_demo": True}, code="c"))
    assert response.status_code == 201
    assert response.json()["restaurant"]["is_demo"] is False


async def test_an_unknown_timezone_is_refused(staff):
    """`admission.py` falls back to UTC rather than raising, so a typo here
    would silently put a Hyderabad kitchen on UTC and let it take 3am orders.
    """
    response = await staff.post(
            "/api/admin/restaurants/onboard",
            json=onboard_body(restaurant={"name": "Typo Place", "timezone": "Asia/Hyderabad"}, code="c"),
        )
    assert response.status_code == 422


async def test_a_valid_timezone_is_accepted(staff):
    response = await staff.post(
            "/api/admin/restaurants/onboard",
            json=onboard_body(restaurant={"name": "Good Place", "timezone": "Asia/Kolkata"}, code="c"),
        )
    assert response.status_code == 201


@pytest.mark.parametrize("phone", ["+919000000001", "90000 00001", "abc", "12345"])
async def test_a_badly_formatted_phone_is_refused(staff, phone):
    response = await staff.post("/api/admin/restaurants/onboard", json=onboard_body(restaurant={"name": "Phone Place", "whatsapp_phone": phone}, code="c"))
    assert response.status_code == 422


async def test_a_tax_rate_above_one_is_refused(staff):
    """The column is Numeric(5, 4) — a rate, not a percentage."""
    response = await staff.post("/api/admin/restaurants/onboard", json=onboard_body(restaurant={"name": "Taxy", "tax_rate": 5}, code="c"))
    assert response.status_code == 422


# ----------------------------------------------------------------- read, edit


async def test_an_unknown_restaurant_is_404(staff):
    assert (await staff.get("/api/admin/restaurants/99999")).status_code == 404


async def test_patch_applies_only_what_was_sent(staff):
    created = (
        await staff.post(
            "/api/admin/restaurants/onboard",
            json=onboard_body(restaurant={"name": "Half Set", "cuisine": "Biryani", "prep_time_minutes": 45}, code="c"),
        )
    ).json()["restaurant"]

    updated = (
        await staff.patch(
            f"/api/admin/restaurants/{created['id']}", json={"cuisine": "Chinese"}
        )
    ).json()

    assert updated["cuisine"] == "Chinese"
    # Untouched, not blanked — the difference between PATCH and PUT.
    assert updated["prep_time_minutes"] == 45
    assert updated["name"] == "Half Set"


async def test_the_slug_cannot_be_changed(staff):
    """It names the provider app and scopes every menu slug beneath it."""
    created = (
        await staff.post("/api/admin/restaurants/onboard", json=onboard_body(restaurant={"name": "Fixed Slug"}, code="c"))
    ).json()["restaurant"]

    updated = (
        await staff.patch(
            f"/api/admin/restaurants/{created['id']}", json={"slug": "something-else"}
        )
    ).json()

    assert updated["slug"] == created["slug"]


# ----------------------------------------------------------------------- list


async def test_the_list_hides_demo_restaurants_by_default(staff, db):
    db.add(Restaurant(slug="seeded-demo", name="Seeded Demo", is_demo=True))
    await db.commit()
    await staff.post("/api/admin/restaurants/onboard", json=onboard_body(restaurant={"name": "Real One"}, code="c"))

    names = [r["name"] for r in (await staff.get("/api/admin/restaurants")).json()]
    assert names == ["Real One"]

    with_demo = await staff.get("/api/admin/restaurants?include_demo=true")
    assert {r["name"] for r in with_demo.json()} == {"Real One", "Seeded Demo"}


async def test_the_list_can_be_searched_by_name_or_slug(staff, graph):
    await staff.post("/api/admin/restaurants/onboard", json=onboard_body(restaurant={"name": "Paradise Biryani"}, code="c"))
    # A second restaurant needs a second number — `phone_number_id` is UNIQUE
    # because it is the key inbound messages are routed on.
    graph.waba, graph.pnid = "waba-2", "pnid-2"
    graph._posted = False
    await staff.post("/api/admin/restaurants/onboard", json=onboard_body(restaurant={"name": "Chutneys"}, code="c"))

    hits = (await staff.get("/api/admin/restaurants?q=paradise")).json()
    assert [r["name"] for r in hits] == ["Paradise Biryani"]


async def test_a_restaurant_with_no_connection_lists_with_none(staff, db):
    """Onboarding always creates a connection, so this needs a row that did not
    come through it — a seeded listing, or one that predates Embedded Signup.

    The outer join still has to render those without failing.
    """
    db.add(Restaurant(slug="seeded", name="Seeded Kitchen"))
    await db.commit()

    row = (await staff.get("/api/admin/restaurants")).json()[0]
    assert row["name"] == "Seeded Kitchen"
    assert row["whatsapp"] is None


async def test_no_response_can_carry_a_credential(staff):
    """The list and detail payloads, checked as raw text.

    `connection_out()` builds field by field so this is structurally true — but
    asserting it on the wire is what would catch somebody switching it to
    `from_attributes` for convenience.
    """
    created = (
        await staff.post("/api/admin/restaurants/onboard", json=onboard_body(restaurant={"name": "Secret Keeper"}, code="c"))
    ).json()["restaurant"]

    for path in ("/api/admin/restaurants", f"/api/admin/restaurants/{created['id']}"):
        response = await staff.get(path)
        # Assert the fetch SUCCEEDED first. A 404 body contains none of these
        # strings either, so without this the test would pass while checking
        # an error message.
        assert response.status_code == 200, path
        assert "Secret Keeper" in response.text, path

        body = response.text.lower()
        assert "credentials_encrypted" not in body
        assert "access_token" not in body
        assert "app_token" not in body


# ------------------------------------------------------------ restaurant tags
#
# What the kitchen calls itself, in its own words. Bounded here rather than at
# the column because every tag becomes another term in an `ilike` over the
# craving-search path — an unbounded array is an unbounded scan on the surface
# a diner waits on.


async def test_tags_round_trip(staff, db):
    created = (await staff.post(
        "/api/admin/restaurants/onboard",
        json=onboard_body(restaurant={"name": "Bawarchi", "tags": ["tiffin", "late-night"]}, code="c"),
    )).json()["restaurant"]

    assert created["tags"] == ["tiffin", "late-night"]


async def test_tags_are_lowercased_and_deduplicated(staff):
    """"Biryani" and "biryani" are the same claim about the same kitchen.

    Cleaned rather than refused — telling somebody off for capitalising is not
    worth a 422.
    """
    created = (await staff.post(
        "/api/admin/restaurants/onboard",
        json=onboard_body(restaurant={"name": "Shah Ghouse",
                             "tags": ["Biryani", "biryani", "  TIFFIN  "]}, code="c"),
    )).json()["restaurant"]

    assert created["tags"] == ["biryani", "tiffin"]


async def test_the_order_a_kitchen_typed_is_kept(staff):
    """A `set` would shuffle these, and the first tag is the one it leads with."""
    created = (await staff.post(
        "/api/admin/restaurants/onboard",
        json=onboard_body(restaurant={"name": "Mehfil",
                             "tags": ["zzz", "aaa", "mmm"]}, code="c"),
    )).json()["restaurant"]

    assert created["tags"] == ["zzz", "aaa", "mmm"]


async def test_too_many_tags_is_refused(staff):
    response = await staff.post(
        "/api/admin/restaurants/onboard",
        json=onboard_body(restaurant={"name": "Greedy", "tags": [f"tag{n}" for n in range(13)]}, code="c"),
    )
    assert response.status_code == 422


async def test_a_long_tag_is_trimmed_not_refused(staff):
    """Bounded, but not at the cost of a 422 for one over-enthusiastic word."""
    created = (await staff.post(
        "/api/admin/restaurants/onboard",
        json=onboard_body(restaurant={"name": "Verbose", "tags": ["x" * 200]}, code="c"),
    )).json()["restaurant"]

    assert created["tags"] == ["x" * 24]


async def test_tags_can_be_cleared(staff, db):
    """An empty list is a real edit, not an absent field."""
    created = (await staff.post(
        "/api/admin/restaurants/onboard",
        json=onboard_body(restaurant={"name": "Bawarchi", "tags": ["tiffin"]}, code="c"),
    )).json()["restaurant"]

    updated = (await staff.patch(
        f"/api/admin/restaurants/{created['id']}", json={"tags": []}
    )).json()

    assert updated["tags"] == []


async def test_a_restaurant_with_no_tags_gets_an_empty_list_not_null(staff):
    """One state for one thing — every read does `r.tags or []` otherwise."""
    created = (await staff.post(
        "/api/admin/restaurants/onboard",
        json=onboard_body(restaurant={"name": "Plain"}, code="c"),
    )).json()["restaurant"]

    assert created["tags"] == []
