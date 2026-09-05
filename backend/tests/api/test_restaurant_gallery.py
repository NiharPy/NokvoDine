"""Five pictures besides the cover: what is stored, and what is refused.

⚠️ THE COVER IS NOT ELEMENT ZERO OF THE GALLERY, and most of these tests exist
to keep it that way. The cover is the one picture a kitchen is identified by —
`components/dine/market/Cover.tsx` reads that column and nothing else — so a
later "simplification" that merges the two would change which picture a
restaurant is known by whenever somebody reordered a list.
"""

from __future__ import annotations

import pytest
from httpx import AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Restaurant, UserRole
from app.schemas.admin import MAX_GALLERY

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def staff_client(client: AsyncClient, make_user, sign_in):
    sign_in(client, await make_user("Rep", role=UserRole.superadmin))
    return client


async def test_a_restaurant_starts_with_no_pictures(
    staff_client: AsyncClient, restaurant: Restaurant
):
    """Empty array, never null — every read does `or []` anyway, and a column
    that is sometimes null and sometimes empty is two states meaning one."""
    body = (await staff_client.get(f"/api/admin/restaurants/{restaurant.id}")).json()

    assert body["gallery_image_urls"] == []


async def test_pictures_are_stored_in_the_order_they_were_sent(
    staff_client: AsyncClient, restaurant: Restaurant, db: AsyncSession
):
    urls = [f"https://cdn.example/photo-{n}.jpg" for n in range(3)]

    r = await staff_client.patch(
        f"/api/admin/restaurants/{restaurant.id}", json={"gallery_image_urls": urls}
    )

    assert r.status_code == 200
    assert r.json()["gallery_image_urls"] == urls

    await db.refresh(restaurant)
    assert restaurant.gallery_image_urls == urls


async def test_blanks_are_dropped_rather_than_refused(
    staff_client: AsyncClient, restaurant: Restaurant
):
    """The console renders five inputs; a kitchen with two photographs leaves
    three empty. A 422 there would be the form fighting the person filling it."""
    r = await staff_client.patch(
        f"/api/admin/restaurants/{restaurant.id}",
        json={
            "gallery_image_urls": [
                "https://cdn.example/a.jpg",
                "",
                "   ",
                "https://cdn.example/b.jpg",
                "",
            ]
        },
    )

    assert r.status_code == 200
    assert r.json()["gallery_image_urls"] == [
        "https://cdn.example/a.jpg",
        "https://cdn.example/b.jpg",
    ]


async def test_the_same_picture_twice_is_stored_once(
    staff_client: AsyncClient, restaurant: Restaurant
):
    r = await staff_client.patch(
        f"/api/admin/restaurants/{restaurant.id}",
        json={"gallery_image_urls": ["https://cdn.example/a.jpg"] * 3},
    )

    assert r.json()["gallery_image_urls"] == ["https://cdn.example/a.jpg"]


async def test_more_than_five_is_refused(
    staff_client: AsyncClient, restaurant: Restaurant
):
    r = await staff_client.patch(
        f"/api/admin/restaurants/{restaurant.id}",
        json={
            "gallery_image_urls": [
                f"https://cdn.example/{n}.jpg" for n in range(MAX_GALLERY + 1)
            ]
        },
    )

    assert r.status_code == 422


@pytest.mark.parametrize(
    "url",
    [
        pytest.param("not-a-url", id="no-scheme"),
        pytest.param("javascript:alert(1)", id="javascript"),
        pytest.param("/relative/path.jpg", id="relative"),
        pytest.param("ftp://host/a.jpg", id="ftp"),
    ],
)
async def test_a_value_that_is_not_an_http_url_is_refused(
    staff_client: AsyncClient, restaurant: Restaurant, url: str
):
    """⚠️ CHECKED HERE BECAUSE IT CANNOT FAIL ANYWHERE USEFUL LATER. These are
    rendered by `next/image`; a value that is not a URL fails at a diner's
    browser days later, as a broken picture, with nothing in any log."""
    r = await staff_client.patch(
        f"/api/admin/restaurants/{restaurant.id}", json={"gallery_image_urls": [url]}
    )

    assert r.status_code == 422


async def test_sending_the_list_replaces_it(
    staff_client: AsyncClient, restaurant: Restaurant
):
    """Replace, not append — otherwise a picture could never be removed."""
    await staff_client.patch(
        f"/api/admin/restaurants/{restaurant.id}",
        json={"gallery_image_urls": ["https://cdn.example/a.jpg"]},
    )
    r = await staff_client.patch(
        f"/api/admin/restaurants/{restaurant.id}",
        json={"gallery_image_urls": ["https://cdn.example/b.jpg"]},
    )

    assert r.json()["gallery_image_urls"] == ["https://cdn.example/b.jpg"]


async def test_an_empty_list_clears_them(
    staff_client: AsyncClient, restaurant: Restaurant
):
    await staff_client.patch(
        f"/api/admin/restaurants/{restaurant.id}",
        json={"gallery_image_urls": ["https://cdn.example/a.jpg"]},
    )
    r = await staff_client.patch(
        f"/api/admin/restaurants/{restaurant.id}", json={"gallery_image_urls": []}
    )

    assert r.json()["gallery_image_urls"] == []


async def test_omitting_the_field_leaves_the_pictures_alone(
    staff_client: AsyncClient, restaurant: Restaurant
):
    """PATCH semantics: absent means "leave it", which is not the same as []."""
    await staff_client.patch(
        f"/api/admin/restaurants/{restaurant.id}",
        json={"gallery_image_urls": ["https://cdn.example/a.jpg"]},
    )
    r = await staff_client.patch(
        f"/api/admin/restaurants/{restaurant.id}", json={"name": "Renamed Kitchen"}
    )

    assert r.json()["gallery_image_urls"] == ["https://cdn.example/a.jpg"]


async def test_the_gallery_is_not_the_cover(
    staff_client: AsyncClient, restaurant: Restaurant
):
    """⚠️ THE ONE THAT MATTERS. They are two columns and they stay two.

    Setting pictures must not set the cover, and changing the cover must not
    reach into the pictures — otherwise a kitchen's identity changes whenever
    somebody edits a gallery.
    """
    only_pictures = await staff_client.patch(
        f"/api/admin/restaurants/{restaurant.id}",
        json={"gallery_image_urls": ["https://cdn.example/a.jpg"]},
    )
    # Pictures alone do not promote themselves into the cover: the card still
    # falls through to a dish photo and then to a typographic cover.
    assert only_pictures.json()["cover_image_url"] is None
    assert only_pictures.json()["gallery_image_urls"] == ["https://cdn.example/a.jpg"]

    changed_cover = await staff_client.patch(
        f"/api/admin/restaurants/{restaurant.id}",
        json={"cover_image_url": "https://cdn.example/storefront.jpg"},
    )
    assert changed_cover.json()["cover_image_url"] == "https://cdn.example/storefront.jpg"
    assert changed_cover.json()["gallery_image_urls"] == ["https://cdn.example/a.jpg"]


async def test_an_explicit_null_does_not_clear_a_field_on_this_route(
    staff_client: AsyncClient, restaurant: Restaurant
):
    """⚠️ PRE-EXISTING, AND NOT SPECIFIC TO PICTURES — recorded because it
    surprises. `update_restaurant` filters `if v is not None` AFTER
    `exclude_unset`, so an explicit `null` is dropped rather than applied and
    NO nullable field on this route can be cleared by sending null.

    Clearing the gallery works because `[]` is not None. Clearing the cover has
    no route today. `PATCH /api/admin/leads` deliberately went the other way
    (README §84) — there, `exclude_unset` alone means a rep can erase their own
    note — so the two are a real inconsistency, not a rule.
    """
    await staff_client.patch(
        f"/api/admin/restaurants/{restaurant.id}",
        json={"cover_image_url": "https://cdn.example/storefront.jpg"},
    )

    r = await staff_client.patch(
        f"/api/admin/restaurants/{restaurant.id}", json={"cover_image_url": None}
    )

    assert r.json()["cover_image_url"] == "https://cdn.example/storefront.jpg"
