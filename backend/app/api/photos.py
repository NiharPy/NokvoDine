"""`/api/photos` — the pictures a diner sees on `/dine`.

⚠️ **THE DISPLAY HALF HAS EXISTED SINCE §64 AND NOTHING COULD SET IT.** Both
columns are old, and `/dine` already renders them: `Cover.tsx` reads
`cover_image_url` through its three tiers, and `RestaurantPage.tsx` draws
`gallery_image_urls` as "Inside <name>". The only way to fill either was
`PATCH /api/admin/restaurants/{id}` with a URL — a staff-only route that takes
a URL rather than a FILE, so even a rep had to have uploaded the image
somewhere else first. An owner with a photograph on their phone had no path at
all.

⚠️ **THE COVER IS NOT THE FIRST GALLERY PHOTO, AND THESE ROUTES KEEP THEM
APART.** `app/models/restaurant.py` argues it: the cover is the one picture a
kitchen is IDENTIFIED by, and folding it into an ordered list makes a
restaurant's identity change because somebody dragged a photo. So they are two
endpoints, and promoting a gallery photo is not something either offers.

⚠️ **AND THE GALLERY IS NOT A FALLBACK FOR THE COVER.** A kitchen with five
gallery photos and no cover still falls through to `Cover.tsx`'s later tiers,
because "a picture chosen to sit third in a gallery was not chosen to be the
thing the kitchen is known by". Nothing here quietly borrows one for the other.

Its own router rather than fields on `/api/delivery` or `/api/pricing`: neither
is about what a restaurant looks like. Tenant-scoped through
`app/core/tenancy.py`, never from a body or query parameter — the rule
`app/api/whatsapp.py` states and `tests/api/test_route_authz.py` enforces on the
assembled app.
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    HTTPException,
    UploadFile,
    status,
)
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import CurrentUser
from app.core.audit import record
from app.core.db import get_session
from app.core.storage import blob_in, delete_blob, upload_image
from app.core.tenancy import RestaurantId
from app.models.restaurant import Restaurant
from app.schemas.admin import MAX_GALLERY

log = logging.getLogger("nokvo.api.photos")
router = APIRouter(prefix="/api/photos", tags=["photos"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]


class PhotosOut(BaseModel):
    """Every route here returns this, so the console never has to re-read.

    ⚠️ THE WHOLE STATE RATHER THAN WHAT CHANGED. An upload, a delete and the
    initial load all answer the same question — "what pictures does this
    kitchen have" — and a response shaped per-action would make the card
    assemble its own view of the truth from three different payloads.
    """

    cover_image_url: str | None
    gallery_image_urls: list[str]
    #: How many more the gallery will take. On the payload so the card can
    #: disable its own control rather than keeping a copy of `MAX_GALLERY` that
    #: drifts from the server's.
    gallery_slots_left: int


class RemoveIn(BaseModel):
    """Which gallery photo to drop.

    ⚠️ **BY URL, NOT BY INDEX.** An index is a position in a list the caller
    read earlier, and a second tab — or the same owner's second upload — moves
    it. Deleting "number 3" then removes whatever is third NOW, which is a
    photograph nobody chose. The URL names the picture itself.
    """

    url: str


async def _restaurant(db: AsyncSession, restaurant_id: int) -> Restaurant:
    restaurant = await db.get(Restaurant, restaurant_id)
    if restaurant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "restaurant not found")
    return restaurant


def _out(restaurant: Restaurant) -> PhotosOut:
    gallery = list(restaurant.gallery_image_urls or [])
    return PhotosOut(
        cover_image_url=restaurant.cover_image_url,
        gallery_image_urls=gallery,
        gallery_slots_left=max(0, MAX_GALLERY - len(gallery)),
    )


async def _forget(url: str | None) -> None:
    """Delete the stored object behind a URL, if it is one of ours.

    ⚠️ **AFTER THE COMMIT, NEVER BEFORE.** The row is what `/dine` reads; an
    object deleted before the database agreed would leave a page pointing at a
    404. `menu.upload_item_image` orders it the same way and for the same
    reason.

    ⚠️ AND A FAILURE HERE IS SWALLOWED. The owner's change has already
    succeeded, and a storage hiccup must not report their new photograph as
    failed — see `blob_in` for why the worst case is a bounded, listable leak.
    """
    blob = blob_in(url)
    if blob is None:
        return
    try:
        await delete_blob(blob)
    except Exception:  # noqa: BLE001 - see the docstring
        log.warning("could not delete replaced image %s", blob, exc_info=True)


@router.get("", response_model=PhotosOut)
async def get_photos(db: SessionDep, rid: RestaurantId) -> PhotosOut:
    return _out(await _restaurant(db, rid))


@router.post("/cover", response_model=PhotosOut)
async def upload_cover(
    db: SessionDep,
    rid: RestaurantId,
    user: CurrentUser,
    file: UploadFile = File(...),
) -> PhotosOut:
    """Replace the one picture this kitchen is identified by."""
    restaurant = await _restaurant(db, rid)
    previous = restaurant.cover_image_url

    # Upload first, commit second: better to leak one blob than to point the
    # row at an image that was never stored. `menu.upload_item_image` says so
    # too, and the two must not disagree about the order.
    stored = await upload_image(file, prefix=f"r{rid}")
    restaurant.cover_image_url = stored.url
    record(
        db,
        actor=user,
        action="restaurant.cover_set",
        target_type="restaurant",
        target_id=rid,
        # The blob, not the full URL: an audit log read during an incident
        # should not be a directory of CDN links.
        detail={"blob": stored.blob},
    )
    await db.commit()
    await db.refresh(restaurant)

    if previous != stored.url:
        await _forget(previous)
    return _out(restaurant)


@router.delete("/cover", response_model=PhotosOut)
async def remove_cover(
    db: SessionDep, rid: RestaurantId, user: CurrentUser
) -> PhotosOut:
    """Take the cover away.

    ⚠️ **AND `Cover.tsx` HANDLES THE ABSENCE, WHICH IS WHY THIS IS ALLOWED.**
    Its three tiers exist for a kitchen that has no photograph, so a cleared
    cover degrades to a designed state rather than to a broken image. A
    restaurant that has taken its sign down should not be stuck with last
    year's picture because the only way out was to upload another.
    """
    restaurant = await _restaurant(db, rid)
    previous = restaurant.cover_image_url
    if previous is None:
        return _out(restaurant)

    restaurant.cover_image_url = None
    record(
        db,
        actor=user,
        action="restaurant.cover_cleared",
        target_type="restaurant",
        target_id=rid,
    )
    await db.commit()
    await db.refresh(restaurant)
    await _forget(previous)
    return _out(restaurant)


@router.post("/gallery", response_model=PhotosOut)
async def add_gallery_photo(
    db: SessionDep,
    rid: RestaurantId,
    user: CurrentUser,
    file: UploadFile = File(...),
) -> PhotosOut:
    """Add one more picture of the room, the counter, the front, the people."""
    restaurant = await _restaurant(db, rid)
    gallery = list(restaurant.gallery_image_urls or [])

    # ⚠️ REFUSED BEFORE THE UPLOAD, so a rejected photo costs no storage and no
    # waiting. The cap is the same `MAX_GALLERY` the staff schema validates —
    # one number, so the two surfaces cannot disagree about how many is too
    # many.
    if len(gallery) >= MAX_GALLERY:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"A kitchen shows at most {MAX_GALLERY} pictures besides its cover. "
            "Remove one to add another.",
        )

    stored = await upload_image(file, prefix=f"r{rid}")
    # ⚠️ **A NEW LIST, NOT `.append`.** `gallery_image_urls` is a `JSONColumn`;
    # mutating the list in place leaves SQLAlchemy's change detection unaware
    # that anything happened and the UPDATE is never emitted. The upload
    # succeeds, the response looks right, and the photo is gone on reload.
    restaurant.gallery_image_urls = [*gallery, stored.url]
    record(
        db,
        actor=user,
        action="restaurant.gallery_added",
        target_type="restaurant",
        target_id=rid,
        detail={"blob": stored.blob, "count": len(gallery) + 1},
    )
    await db.commit()
    await db.refresh(restaurant)
    return _out(restaurant)


@router.post("/gallery/remove", response_model=PhotosOut)
async def remove_gallery_photo(
    db: SessionDep,
    rid: RestaurantId,
    user: CurrentUser,
    body: Annotated[RemoveIn, Body()],
) -> PhotosOut:
    """Drop one gallery picture, named by its URL.

    ⚠️ **A POST RATHER THAN A DELETE WITH A BODY.** A DELETE carrying a body is
    permitted and widely mishandled — proxies and clients drop it — and the one
    thing this request must not do is arrive without the field that says WHICH
    photo. See `RemoveIn` for why it is not an index.

    ⚠️ AND REMOVING ONE THAT IS NOT THERE IS NOT AN ERROR. Two tabs, or a
    double tap, should both end with the photo gone rather than with a 404 that
    tells the owner something is wrong when they got the outcome they wanted.
    """
    restaurant = await _restaurant(db, rid)
    gallery = list(restaurant.gallery_image_urls or [])
    if body.url not in gallery:
        return _out(restaurant)

    restaurant.gallery_image_urls = [url for url in gallery if url != body.url]
    record(
        db,
        actor=user,
        action="restaurant.gallery_removed",
        target_type="restaurant",
        target_id=rid,
        detail={"count": len(restaurant.gallery_image_urls)},
    )
    await db.commit()
    await db.refresh(restaurant)
    await _forget(body.url)
    return _out(restaurant)
