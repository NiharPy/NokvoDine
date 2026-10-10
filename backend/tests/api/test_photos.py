"""`/api/photos` — the pictures an owner puts on their own `/dine` page.

⚠️ **THE DISPLAY HALF PREDATES THESE ROUTES BY MONTHS AND NOTHING COULD FILL
IT.** `Cover.tsx` has read `cover_image_url` since §64 and `RestaurantPage.tsx`
has drawn `gallery_image_urls` as "Inside <name>"; the only writer was
`PATCH /api/admin/restaurants/{id}`, staff-only and taking a URL rather than a
file. An owner with a photograph on their phone had no path at all.

⚠️ **AND THE COVER IS NOT THE FIRST GALLERY PHOTO.** `app/models/restaurant.py`
argues it — folding them together makes a restaurant's identity change because
somebody dragged a photo — so the two are separate endpoints and
`test_the_cover_and_the_gallery_do_not_borrow_from_each_other` pins it.
"""

from __future__ import annotations

import pytest

from app.models import Restaurant, UserRole
from app.schemas.admin import MAX_GALLERY

pytestmark = pytest.mark.asyncio

URL = "/api/photos"

#: The smallest thing Pillow will open as an image. A 1×1 PNG.
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000a49444154789c6300010000050001"
    "0d0a2db40000000049454e44ae426082"
)


def _file(name: str = "front.png"):
    return {"file": (name, PNG, "image/png")}


@pytest.fixture
async def owner(client, make_user, sign_in, restaurant):
    user = await make_user("asha", role=UserRole.owner, restaurant=restaurant)
    sign_in(client, user)
    return client, restaurant


@pytest.fixture(autouse=True)
def _storage(monkeypatch):
    """Store nothing; return what storing would have.

    ⚠️ STUBBED AT `upload_image`, NOT AT THE SDK. These tests are about the
    row, the cap and the ordering — not about Spaces — and a stub any lower
    would be testing the Azure client's call signature.
    """
    counter = iter(range(1, 99))

    async def fake_upload(upload, prefix):
        from app.core.storage import StoredImage

        n = next(counter)
        blob = f"{prefix}/photo{n}.jpg"
        return StoredImage(
            f"https://cdn.example.test/{blob}", blob, None
        )

    monkeypatch.setattr("app.api.photos.upload_image", fake_upload)

    removed: list[str] = []
    monkeypatch.setattr("app.api.photos.delete_blob", lambda b: removed.append(b))
    return removed


# ------------------------------------------------------------------ the cover


async def test_an_owner_can_set_the_picture_their_kitchen_is_known_by(owner, db):
    client, restaurant = owner

    answer = await client.post(f"{URL}/cover", files=_file())

    assert answer.status_code == 200, answer.text
    assert answer.json()["cover_image_url"].endswith("photo1.jpg")
    await db.refresh(restaurant)
    assert restaurant.cover_image_url.endswith("photo1.jpg")


async def test_the_cover_can_be_taken_away(owner, db):
    """⚠️ ALLOWED BECAUSE `Cover.tsx` HANDLES THE ABSENCE. Its tiers exist for a
    kitchen with no photograph, so a cleared cover degrades to a designed state
    rather than a broken image."""
    client, restaurant = owner
    await client.post(f"{URL}/cover", files=_file())

    answer = await client.delete(f"{URL}/cover")

    assert answer.status_code == 200
    assert answer.json()["cover_image_url"] is None
    await db.refresh(restaurant)
    assert restaurant.cover_image_url is None


async def test_clearing_a_cover_that_is_already_gone_is_not_an_error(owner):
    client, _ = owner
    assert (await client.delete(f"{URL}/cover")).status_code == 200


# ---------------------------------------------------------------- the gallery


async def test_gallery_photos_accumulate_in_the_order_they_were_added(owner, db):
    """⚠️ **AND THE LIST IS REPLACED, NOT MUTATED, WHICH IS THE BUG THIS
    CATCHES.** `gallery_image_urls` is a `JSONColumn`: appending in place leaves
    SQLAlchemy's change detection unaware anything happened, so no UPDATE is
    emitted. The upload succeeds, the response looks right, and the photo is
    gone on reload — which is why this re-reads from the database.
    """
    client, restaurant = owner

    await client.post(f"{URL}/gallery", files=_file("room.png"))
    second = await client.post(f"{URL}/gallery", files=_file("counter.png"))

    assert second.status_code == 200, second.text
    assert len(second.json()["gallery_image_urls"]) == 2

    # The row itself, not the response that claimed it.
    fresh = await db.get(Restaurant, restaurant.id)
    await db.refresh(fresh)
    assert [u.rsplit("/", 1)[-1] for u in fresh.gallery_image_urls] == [
        "photo1.jpg",
        "photo2.jpg",
    ]


async def test_the_gallery_is_capped_and_says_so_before_uploading(owner, db):
    """⚠️ REFUSED BEFORE THE UPLOAD, so a rejected photo costs no storage and no
    waiting on a phone connection."""
    client, _ = owner
    for n in range(MAX_GALLERY):
        assert (await client.post(f"{URL}/gallery", files=_file(f"{n}.png"))).status_code == 200

    refused = await client.post(f"{URL}/gallery", files=_file("extra.png"))

    assert refused.status_code == 422
    assert str(MAX_GALLERY) in refused.json()["detail"]
    assert (await client.get(URL)).json()["gallery_slots_left"] == 0


async def test_a_gallery_photo_is_removed_by_url_not_by_position(owner, db):
    """⚠️ **BY URL, BECAUSE AN INDEX MOVES.** A second tab, or the owner's own
    next upload, shifts positions — deleting "number 2" would then remove
    whatever is second NOW, a photograph nobody chose."""
    client, restaurant = owner
    await client.post(f"{URL}/gallery", files=_file("a.png"))
    await client.post(f"{URL}/gallery", files=_file("b.png"))
    listing = (await client.get(URL)).json()["gallery_image_urls"]
    first = listing[0]

    answer = await client.post(f"{URL}/gallery/remove", json={"url": first})

    assert answer.status_code == 200
    assert answer.json()["gallery_image_urls"] == listing[1:]
    fresh = await db.get(Restaurant, restaurant.id)
    await db.refresh(fresh)
    assert first not in fresh.gallery_image_urls


async def test_removing_a_photo_that_is_not_there_is_not_an_error(owner):
    """Two tabs, or a double tap, should both end with the photo gone rather
    than with a 404 telling the owner something is wrong."""
    client, _ = owner
    answer = await client.post(
        f"{URL}/gallery/remove", json={"url": "https://cdn.example.test/nope.jpg"}
    )

    assert answer.status_code == 200
    assert answer.json()["gallery_image_urls"] == []


# ------------------------------------------------- the two are kept apart


async def test_the_cover_and_the_gallery_do_not_borrow_from_each_other(owner, db):
    """⚠️ **THE MODEL'S OWN RULE, AT THE HTTP LAYER.** The cover is the one
    picture a kitchen is IDENTIFIED by; the gallery is an ordered set somebody
    may reorder. A gallery upload that also filled an empty cover would make a
    restaurant's identity a side effect of adding a third photo of the counter.
    """
    client, restaurant = owner

    await client.post(f"{URL}/gallery", files=_file("room.png"))
    state = (await client.get(URL)).json()

    assert state["cover_image_url"] is None
    assert len(state["gallery_image_urls"]) == 1

    # And the reverse: setting a cover does not add to the gallery.
    await client.post(f"{URL}/cover", files=_file("front.png"))
    state = (await client.get(URL)).json()
    assert state["cover_image_url"] is not None
    assert len(state["gallery_image_urls"]) == 1


# ------------------------------------------------------------------ the gate


async def test_another_restaurants_owner_cannot_touch_these_photos(
    client, make_user, sign_in, restaurant, db
):
    """Tenant-scoped through `app/core/tenancy.py`, never from a body — so an
    owner signed in to one kitchen writes to that kitchen and no other."""
    other = Restaurant(name="Someone Else", slug="someone-else")
    db.add(other)
    await db.commit()
    await db.refresh(other)

    intruder = await make_user("ravi", role=UserRole.owner, restaurant=other)
    sign_in(client, intruder)

    await client.post(f"{URL}/cover", files=_file())

    # Their own restaurant got it; the fixture's did not.
    await db.refresh(other)
    await db.refresh(restaurant)
    assert other.cover_image_url is not None
    assert restaurant.cover_image_url is None
