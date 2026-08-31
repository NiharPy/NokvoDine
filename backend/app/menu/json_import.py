"""A whole menu, pasted as JSON, in one transaction.

The PDF importer (`app/menu/importer.py`) exists because an extractor's guesses
must be reviewed before they reach a diner: it stages proposals, somebody ticks
them, and only then do they become dishes. **This path has no extractor and
nothing to guess.** The operator typed the JSON; asking them to review their own
typing would be theatre, and the review UI would be the same list they just
pasted.

⚠️ SO THE SAFETY COMES FROM SOMEWHERE ELSE, AND IT HAS TO. Three rules replace
the review step:

    a duplicate is SKIPPED and NAMED     nothing already on the menu can change
    the price bound refuses paise        `app/schemas/menu_json.py`
    one transaction                      a half-imported menu is worse than none

⚠️ SKIPPED, NOT UPDATED, AND THAT IS THE CHOSEN TRADE. Matching on name means a
second paste of a corrected JSON does nothing to the dish it was correcting —
the operator has to delete it first. In exchange, no paste can ever silently
change a price a diner is being quoted, which is the failure this codebase
spends most of its rules on. Named in the result so "3 skipped" is an answer
rather than an investigation.
"""

from __future__ import annotations

import logging

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.menu.slugs import unique_slug
from app.models import MenuCategory, MenuItem, TasteNode
from app.schemas.menu_json import MenuItemJSON, MenuJSONResult, SkippedOut

log = logging.getLogger("nokvo.menu.json_import")


def _fold(text: str) -> str:
    """How two names are compared. Case and spacing only.

    ⚠️ NOT FUZZY, DELIBERATELY. `app/taste/vocabulary.py` refuses fuzzy matching
    because "a near-miss writes a durable wrong belief about a person"; here a
    near-miss silently drops a dish the restaurant meant to add. "Paneer Tikka"
    and "Paneer Tikka Masala" are two dishes, and any matcher loose enough to
    unify them is one that loses menus.
    """
    return " ".join(text.split()).lower()


async def import_items(
    db: AsyncSession, restaurant_id: int, items: list[MenuItemJSON]
) -> MenuJSONResult:
    """Add every dish that is not already there. ONE TRANSACTION.

    Returns what happened, in the words the console shows.
    """
    existing_items = (
        (
            await db.execute(
                select(MenuItem).where(MenuItem.restaurant_id == restaurant_id)
            )
        )
        .scalars()
        .all()
    )
    on_menu = {_fold(item.name) for item in existing_items}

    categories, created_categories = await _categories(db, restaurant_id, items)

    # Where new dishes go in each category. Read once per category rather than
    # per dish, so a paste of forty items does not do forty max() scans.
    next_order: dict[int, int] = {}
    for item in existing_items:
        next_order[item.category_id] = max(
            next_order.get(item.category_id, -1), item.sort_order
        )

    added = 0
    skipped: list[SkippedOut] = []
    # ⚠️ DUPLICATES WITHIN THE PASTE COUNT TOO. A JSON listing the same dish
    # twice is a mistake in the paste, not in the menu, and importing both would
    # produce two rows that only differ by slug suffix.
    seen_in_paste: set[str] = set()

    for entry in items:
        key = _fold(entry.name)
        if key in on_menu:
            skipped.append(
                SkippedOut(name=entry.name, reason="already on the menu")
            )
            continue
        if key in seen_in_paste:
            skipped.append(
                SkippedOut(name=entry.name, reason="listed twice in this paste")
            )
            continue
        seen_in_paste.add(key)

        category = categories[_fold(entry.category)]
        order = next_order.get(category.id, -1) + 1
        next_order[category.id] = order

        db.add(
            MenuItem(
                category_id=category.id,
                restaurant_id=restaurant_id,
                slug=await unique_slug(db, MenuItem, entry.name, restaurant_id),
                name=entry.name,
                # Converted once, in the schema. See its docstring.
                price_paise=entry.price_paise,
                description=entry.description,
                veg=entry.veg,
                spice=entry.spice,
                tags=entry.tags,
                ingredients=entry.ingredients,
                available=entry.available,
                popular=entry.popular,
                calories=entry.calories,
                protein_g=entry.protein_g,
                carbs_g=entry.carbs_g,
                fat_g=entry.fat_g,
                sort_order=order,
            )
        )
        added += 1

    await db.commit()
    log.info(
        "menu JSON import: %d added, %d skipped, %d categories, restaurant %s",
        added, len(skipped), created_categories, restaurant_id,
    )

    result = MenuJSONResult(
        added=added,
        skipped=len(skipped),
        categories_created=created_categories,
        skipped_items=skipped[:20],
    )

    if added:
        result = result.model_copy(
            update={"taste_mapped": await _remap_taste(db, restaurant_id)}
        )
    return result


async def _categories(
    db: AsyncSession, restaurant_id: int, items: list[MenuItemJSON]
) -> tuple[dict[str, MenuCategory], int]:
    """The categories this paste needs, creating the missing ones.

    MATCHED ON TITLE, CASE-INSENSITIVELY — the same rule
    `MenuImporter._categories` follows, and for its reason: a second import of
    one menu must add dishes to "Starters" rather than create "starters" beside
    it. Slugs still come from `unique_slug`, so two genuinely different titles
    cannot collide on `(restaurant_id, slug)`.
    """
    existing = list(
        (
            await db.execute(
                select(MenuCategory).where(
                    MenuCategory.restaurant_id == restaurant_id
                )
            )
        )
        .scalars()
        .all()
    )
    by_title = {_fold(c.title): c for c in existing}

    out: dict[str, MenuCategory] = {}
    created = 0
    next_order = max((c.sort_order for c in existing), default=-1) + 1

    for entry in items:
        key = _fold(entry.category)
        if key in out:
            continue
        found = by_title.get(key)
        if found is None:
            found = MenuCategory(
                restaurant_id=restaurant_id,
                slug=await unique_slug(
                    db, MenuCategory, entry.category, restaurant_id
                ),
                title=entry.category,
                sort_order=next_order,
            )
            db.add(found)
            next_order += 1
            created += 1
            by_title[key] = found
        out[key] = found

    # Flush so every category has an id before dishes reference it — and note
    # that after this, "which of these are new" is no longer answerable, which
    # is why `created` is counted above rather than derived after.
    await db.flush()
    return out, created


async def _remap_taste(db: AsyncSession, restaurant_id: int) -> bool:
    """Re-map this restaurant's menu onto the taste vocabulary.

    ⚠️ A NEW DISH IS INVISIBLE TO THE GRAPH UNTIL THIS RUNS. `app/taste/mapper.py`
    is delete-then-insert scoped to one restaurant, and today it is only ever
    called from `python -m app.taste.build` — so a menu edited through any path
    leaves `menu_item_taste_edges` stale until somebody runs a CLI. That is a
    wider gap than this module; running it here at least means a pasted menu is
    never born invisible.

    ⚠️ BEST EFFORT, AND AFTER THE COMMIT. The dishes are already saved. A
    mapping failure must not roll back a menu somebody just imported — it
    degrades the graph, which is recoverable by rerunning the CLI, rather than
    losing the import, which is not.

    ⚠️ AND THE ROLLBACK IS PART OF "BEST EFFORT", not tidiness. `map_restaurant`
    is delete-then-insert and commits at the end; catching its failure without
    rolling back leaves the session holding a dead transaction, and the caller's
    next statement — the staff route's audit row — dies on an error that has
    nothing to do with it. Rolling back also restores the edges the delete had
    removed, which matters more: a mapping that fails halfway must leave the
    graph as it was, not empty.
    """
    # ⚠️ AN UNSEEDED VOCABULARY IS NOT AN ERROR, IT IS A DEPLOYMENT THAT HAS NOT
    # RUN `python -m app.taste.build` YET. Every edge would fail its foreign key
    # onto `taste_nodes`, so without this check a perfectly good import logs a
    # stack trace every time and leans on the recovery below to stay upright.
    # One indexed existence check is cheaper than that, and honest: nothing to
    # map onto means nothing was mapped.
    if not await db.scalar(select(TasteNode.key).limit(1)):
        log.info("taste vocabulary is not seeded; skipping re-mapping")
        return False

    try:
        from app.taste.mapper import MenuTasteMapper

        mapped = await MenuTasteMapper(db).map_restaurant(restaurant_id)
        log.info("taste re-mapped after import: %d edges", mapped)
        return True
    except Exception:  # noqa: BLE001 — never fail an import for the graph
        log.exception("taste re-mapping failed after a JSON import")
        await db.rollback()
        return False
