"""Slug generation for console-created menu rows.

MOVED HERE FROM `app/api/menu.py` when the PDF importer arrived, because two
callers now create menu rows and a copied slug generator is two slug generators
that will disagree. `menu_categories` and `menu_items` both carry
`(restaurant_id, slug)` UNIQUE, so a divergence between the copies shows up as
an IntegrityError in whichever path was written second.

Import it; do not reimplement it.
"""

from __future__ import annotations

import re
from itertools import count

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.menu import MenuCategory, MenuItem


async def unique_slug(
    db: AsyncSession,
    model: type[MenuItem] | type[MenuCategory],
    name: str,
    rid: int,
) -> str:
    """A stable, URL-safe id for a console-created row.

    Seeded rows take their slug from `menu.json`; anything created by a person
    or an import has to generate one. Both tables carry the same
    `(restaurant_id, slug)` unique constraint, so collisions get a numeric
    suffix rather than a 500.
    """
    base = re.sub(r"[^a-z0-9]+", "_", name.lower()).strip("_")[:48] or "item"

    taken = set(
        (
            await db.execute(
                select(model.slug).where(
                    model.restaurant_id == rid, model.slug.like(f"{base}%")
                )
            )
        ).scalars()
    )
    if base not in taken:
        return base
    return next(f"{base}_{n}" for n in count(2) if f"{base}_{n}" not in taken)
