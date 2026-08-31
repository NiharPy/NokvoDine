"""Menu CRUD, scoped to the caller's restaurant."""

from typing import Annotated

from fastapi import (
    Body,
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    HTTPException,
    UploadFile,
    status,
)
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.core.db import get_session
from app.core.storage import delete_blob, upload_image
from app.api.auth import CurrentUser
from app.menu import routes as imports
from app.menu.slugs import unique_slug as _unique_slug
from app.core.tenancy import RestaurantId
from app.models import MenuCategory, MenuItem
from app.models.menu_option import MenuOption, MenuOptionGroup
from app.schemas.menu_json import MenuJSONResult
from app.schemas.menu_import import (
    BulkDecision,
    ImportItemUpdate,
    ImportOut,
    ImportRow,
    PublishOut,
)
from app.schemas.menu import (
    SPICE_LEVELS,
    CategoryMove,
    MenuCategoryCreate,
    MenuCategoryOut,
    MenuCategoryUpdate,
    MenuItemCreate,
    MenuItemOut,
    MenuItemUpdate,
)

router = APIRouter(prefix="/api/menu", tags=["menu"])

SessionDep = Annotated[AsyncSession, Depends(get_session)]


async def _get_owned_category(
    db: AsyncSession, category_id: int, rid: int
) -> MenuCategory:
    """404 for both 'missing' and 'not yours' — a distinct 403 would confirm
    the id exists in another restaurant."""
    category = await db.get(MenuCategory, category_id)
    if category is None or category.restaurant_id != rid:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Section not found")
    return category


async def _ordered_categories(db: AsyncSession, rid: int) -> list[MenuCategory]:
    result = await db.execute(
        select(MenuCategory)
        .where(MenuCategory.restaurant_id == rid)
        .order_by(MenuCategory.sort_order, MenuCategory.id)
    )
    return list(result.scalars().all())


def _check_spice(spice: str | None) -> None:
    if spice is not None and spice not in SPICE_LEVELS:
        raise HTTPException(
            status.HTTP_422_UNPROCESSABLE_ENTITY,
            f"spice must be one of {', '.join(SPICE_LEVELS)}",
        )


async def _get_owned_item(db: AsyncSession, item_id: int, rid: int) -> MenuItem:
    """Fetch an item, or 404 if it doesn't exist *or* isn't this tenant's.

    Same response either way, deliberately — a distinct 403 would confirm that
    an id exists in someone else's restaurant.
    """
    # Eager-loaded, because `MenuItemOut` serialises `option_groups` and their
    # options. A lazy load on the way out of an async route is a MissingGreenlet
    # at serialisation time — far from the code that caused it.
    item = (
        await db.execute(
            select(MenuItem)
            .where(MenuItem.id == item_id)
            .options(
                selectinload(MenuItem.option_groups).selectinload(
                    MenuOptionGroup.options
                )
            )
            # POPULATE_EXISTING, because this runs again after a write. Without
            # it SQLAlchemy returns the identity-mapped item with the collection
            # it was loaded with, so a PATCH that deleted every group answered
            # with the groups still in it — a stale read that looks exactly like
            # a failed delete.
            .execution_options(populate_existing=True)
        )
    ).scalar_one_or_none()
    if item is None or item.restaurant_id != rid:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Menu item not found")
    return item


@router.get("", response_model=list[MenuCategoryOut])
async def list_menu(db: SessionDep, rid: RestaurantId) -> list[MenuCategory]:
    result = await db.execute(
        select(MenuCategory)
        .where(MenuCategory.restaurant_id == rid)
        .options(
            selectinload(MenuCategory.items)
            .selectinload(MenuItem.option_groups)
            .selectinload(MenuOptionGroup.options)
        )
        .order_by(MenuCategory.sort_order, MenuCategory.id)
    )
    return list(result.scalars().all())


def _write_groups(db, item: MenuItem, rid: int, groups: list[dict]) -> None:
    """Create this item's option groups and their options, in payload order.

    `restaurant_id` IS STAMPED FROM THE SESSION, never from the body. Both
    tables carry it so that tenant scoping never needs a join, and a caller who
    could set it would be choosing which restaurant owns a priced add-on.

    The payload carries no ids at all — see `MenuOptionGroupIn`. The console
    sends the whole list back on every save and this replaces it wholesale, so
    an id could only ever name a row about to be deleted, or be an opportunity
    to write over another tenant's.
    """
    for order, group in enumerate(groups):
        row = MenuOptionGroup(
            restaurant_id=rid,
            menu_item_id=item.id,
            title=group["title"],
            min_select=group["min_select"],
            max_select=group["max_select"],
            sort_order=order,
        )
        db.add(row)
        row.options = [
            MenuOption(
                restaurant_id=rid,
                name=option["name"],
                price_delta_paise=option["price_delta_paise"],
                available=option["available"],
                is_default=option["is_default"],
                sort_order=index,
            )
            for index, option in enumerate(group["options"])
        ]


@router.post("/items", response_model=MenuItemOut, status_code=status.HTTP_201_CREATED)
async def create_item(
    body: MenuItemCreate, db: SessionDep, rid: RestaurantId
) -> MenuItem:
    _check_spice(body.spice)

    category = await db.get(MenuCategory, body.category_id)
    if category is None or category.restaurant_id != rid:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Category not found")

    # `option_groups` is nested rows, not a column, so it is lifted out before
    # the splat. Everything else still rides it — a scalar field added to
    # `MenuItemCreate` tomorrow is persisted with no change here.
    fields = body.model_dump()
    groups = fields.pop("option_groups", None) or []

    item = MenuItem(
        restaurant_id=rid,
        slug=await _unique_slug(db, MenuItem, body.name, rid),
        **fields,
    )
    db.add(item)
    await db.flush()  # assigns item.id, which the groups need
    _write_groups(db, item, rid, groups)
    await db.commit()
    return await _get_owned_item(db, item.id, rid)


@router.patch("/items/{item_id}", response_model=MenuItemOut)
async def update_item(
    item_id: int, body: MenuItemUpdate, db: SessionDep, rid: RestaurantId
) -> MenuItem:
    item = await _get_owned_item(db, item_id, rid)

    changes = body.model_dump(exclude_unset=True)
    if "spice" in changes:
        _check_spice(changes["spice"])

    # Moving between sections: the *destination* needs the same ownership check
    # as the item. Without it an item could be pushed into another restaurant's
    # section — exactly the cross-tenant leak README §7 guards against.
    if changes.get("category_id") is not None:
        await _get_owned_category(db, changes["category_id"], rid)

    # REPLACED WHOLE when present, left alone when absent. The console holds
    # the entire group list locally and sends it back on save, so there is no
    # meaningful partial update — and merging would need a rule for a group the
    # payload omits, which is the ambiguity `exclude_unset` exists to avoid.
    #
    # RE-DUMPED WITHOUT `exclude_unset`, because that flag is recursive: a group
    # sent without `min_select` came back missing the key entirely rather than
    # carrying its default, and `_write_groups` raised `KeyError` on a payload
    # the schema had already accepted.
    groups = None
    if "option_groups" in changes:
        changes.pop("option_groups")
        groups = [g.model_dump() for g in (body.option_groups or [])]

    for field, value in changes.items():
        setattr(item, field, value)

    if groups is not None:
        for existing in list(item.option_groups):
            await db.delete(existing)
        await db.flush()
        _write_groups(db, item, rid, groups)

    await db.commit()
    return await _get_owned_item(db, item.id, rid)


@router.delete("/items/{item_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_item(item_id: int, db: SessionDep, rid: RestaurantId) -> None:
    item = await _get_owned_item(db, item_id, rid)

    # Take the blob with it. Skipping this leaves objects in the container that
    # nothing references and nobody can identify later.
    blob = item.image_blob

    # order_items.menu_item_id is ON DELETE SET NULL, so history survives this.
    await db.delete(item)
    await db.commit()

    if blob:
        await delete_blob(blob)


# ---------------------------------------------------------------- sections


@router.post(
    "/categories", response_model=MenuCategoryOut, status_code=status.HTTP_201_CREATED
)
async def create_category(
    body: MenuCategoryCreate, db: SessionDep, rid: RestaurantId
) -> MenuCategory:
    existing = await _ordered_categories(db, rid)

    category = MenuCategory(
        restaurant_id=rid,
        slug=await _unique_slug(db, MenuCategory, body.title, rid),
        title=body.title.strip(),
        # Append. Defaulting to 0 would tie with every other new section and
        # leave their relative order undefined.
        sort_order=max((c.sort_order for c in existing), default=-1) + 1,
    )
    db.add(category)
    await db.commit()
    await db.refresh(category, attribute_names=["items"])
    return category


@router.patch("/categories/{category_id}", response_model=MenuCategoryOut)
async def update_category(
    category_id: int, body: MenuCategoryUpdate, db: SessionDep, rid: RestaurantId
) -> MenuCategory:
    category = await _get_owned_category(db, category_id, rid)

    # The slug is left alone on rename. It is the seed's idempotency key, and
    # regenerating it would make the next seed run recreate the original
    # section alongside the renamed one.
    if body.title is not None:
        category.title = body.title.strip()

    await db.commit()
    await db.refresh(category, attribute_names=["items"])
    return category


@router.post("/categories/{category_id}/move", response_model=list[MenuCategoryOut])
async def move_category(
    category_id: int, body: CategoryMove, db: SessionDep, rid: RestaurantId
) -> list[MenuCategory]:
    await _get_owned_category(db, category_id, rid)
    ordered = await _ordered_categories(db, rid)

    # Renumber 0..n-1 first. Seeded rows and console-created rows can share a
    # sort_order, and swapping two equal values is a no-op that looks like a
    # broken button.
    for position, category in enumerate(ordered):
        category.sort_order = position

    index = next(i for i, c in enumerate(ordered) if c.id == category_id)
    target = index - 1 if body.direction == "up" else index + 1

    if 0 <= target < len(ordered):
        ordered[index].sort_order, ordered[target].sort_order = (
            ordered[target].sort_order,
            ordered[index].sort_order,
        )
    # Out of range is a no-op, not an error: the arrows are disabled at the
    # ends, and a race shouldn't 400.

    await db.commit()

    result = await db.execute(
        select(MenuCategory)
        .where(MenuCategory.restaurant_id == rid)
        .options(selectinload(MenuCategory.items))
        .order_by(MenuCategory.sort_order, MenuCategory.id)
    )
    return list(result.scalars().all())


@router.delete("/categories/{category_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_category(
    category_id: int, db: SessionDep, rid: RestaurantId
) -> None:
    category = await _get_owned_category(db, category_id, rid)

    # menu_items.category_id is ON DELETE CASCADE, so letting this through would
    # delete every item in the section *and* strand its Azure blobs, which are
    # only cleaned up by the item routes. Refusing keeps that impossible.
    count = (
        await db.execute(
            select(func.count(MenuItem.id)).where(MenuItem.category_id == category_id)
        )
    ).scalar_one()

    if count:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"“{category.title}” still has {count} item{'s' if count != 1 else ''}. "
            "Move or delete them first.",
        )

    await db.delete(category)
    await db.commit()


# ---------------------------------------------------------------- images


@router.post("/items/{item_id}/image", response_model=MenuItemOut)
async def upload_item_image(
    item_id: int,
    db: SessionDep,
    rid: RestaurantId,
    file: UploadFile = File(...),
) -> MenuItem:
    item = await _get_owned_item(db, item_id, rid)
    previous = item.image_blob

    # Upload first, commit second. If the DB write fails we'd rather leak one
    # blob than point a row at an image that was never stored.
    url, blob_name = await upload_image(file, prefix=f"r{rid}")

    item.image_url = url
    item.image_blob = blob_name
    await db.commit()
    await db.refresh(item)

    # Only now is the old one unreferenced.
    if previous and previous != blob_name:
        await delete_blob(previous)

    return item


@router.delete("/items/{item_id}/image", response_model=MenuItemOut)
async def delete_item_image(
    item_id: int, db: SessionDep, rid: RestaurantId
) -> MenuItem:
    item = await _get_owned_item(db, item_id, rid)
    blob = item.image_blob

    item.image_url = None
    item.image_blob = None
    await db.commit()
    await db.refresh(item)

    if blob:
        await delete_blob(blob)

    return item


# ------------------------------------------------------- importing a PDF menu
#
# THE HANDLERS LIVE IN `app/menu/routes.py`, mounted here and again on the
# staff router. These wrappers exist to bind `rid` from the SESSION and nowhere
# else — `RestaurantId` is the whole tenancy guarantee on this router, and
# `tests/api/test_route_authz.py` fails the build if a route here ever takes a
# `restaurant_id` parameter instead.


@router.post(
    "/imports", response_model=ImportOut, status_code=status.HTTP_201_CREATED
)
async def create_menu_import(
    db: SessionDep,
    rid: RestaurantId,
    background: BackgroundTasks,
    user: CurrentUser,
    file: UploadFile = File(...),
) -> ImportOut:
    return await imports.create_import(db, rid, file, background, user.id)


@router.post("/import-json", response_model=MenuJSONResult)
async def import_menu_json(
    db: SessionDep, rid: RestaurantId, payload: Annotated[object, Body()]
) -> MenuJSONResult:
    """Paste a menu as JSON and add everything on it that is new.

    ⚠️ `Body()` UNTYPED, ON PURPOSE. The payload is either an array or an
    object, and validating it here would mean declaring one of those and
    rejecting the other before `import_json` can normalise them. The real
    validation is `MenuJSONIn`, one function later, and it produces an error
    naming the item and field rather than FastAPI's shape complaint.
    """
    return await imports.import_json(db, rid, payload)


@router.get("/imports", response_model=list[ImportRow])
async def list_menu_imports(db: SessionDep, rid: RestaurantId) -> list[ImportRow]:
    return await imports.list_imports(db, rid)


@router.get("/imports/{import_id}", response_model=ImportOut)
async def get_menu_import(
    import_id: int, db: SessionDep, rid: RestaurantId
) -> ImportOut:
    return await imports.get_import(db, rid, import_id)


@router.patch("/imports/{import_id}/items/{item_id}", response_model=ImportOut)
async def update_menu_import_item(
    import_id: int,
    item_id: int,
    body: ImportItemUpdate,
    db: SessionDep,
    rid: RestaurantId,
) -> ImportOut:
    return await imports.update_item(db, rid, import_id, item_id, body)


@router.post("/imports/{import_id}/decide-all", response_model=ImportOut)
async def decide_all_menu_import_items(
    import_id: int, body: BulkDecision, db: SessionDep, rid: RestaurantId
) -> ImportOut:
    return await imports.decide_all(db, rid, import_id, body)


@router.post("/imports/{import_id}/publish", response_model=PublishOut)
async def publish_menu_import(
    import_id: int, db: SessionDep, rid: RestaurantId
) -> PublishOut:
    return await imports.publish_import(db, rid, import_id)


@router.delete("/imports/{import_id}", status_code=status.HTTP_204_NO_CONTENT)
async def discard_menu_import(
    import_id: int, db: SessionDep, rid: RestaurantId
) -> None:
    await imports.discard_import(db, rid, import_id)
