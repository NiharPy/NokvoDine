"""Seeds the demo restaurants that make cross-restaurant discovery demonstrable.

`app/seed.py` seeds exactly one restaurant, from `menu.json`. Discovery cannot
be built or judged against one restaurant — every ranking, comparison and
"which place" question is degenerate with a single candidate. This loads the
fixtures in `backend/fixtures/restaurants/`.

THREE RULES THIS FILE HOLDS TO

1. **Every row it writes is flagged `is_demo`.** Not read from the fixture —
   forced here. A demo listing shown to a diner as a real business is a
   restaurant that cannot fill the order, so the flag is a correctness
   requirement and must not depend on a fixture author remembering it.

2. **It never links a user account to a demo restaurant.** `app/seed.py` does
   attach unassigned users to its demo restaurant, deliberately, so the console
   has somewhere to land. Doing that here would drop a real operator into a
   fictional restaurant's orders board.

3. **Create-only unless `--reset`**, matching `app/seed.py`. The console owns
   this data once it exists; re-seeding must not silently revert a renamed
   section or an edited price.

Macros stay null, for the reason `app/seed.py` already states: invented calorie
and protein figures look authoritative and are simply made up. Tags and
ingredients are likewise left empty rather than guessed from a description —
`app/taste/mapper.py` derives concepts from name, category, `veg`, `spice` and
price, which are real, and a wrong tag would propagate into the taste graph as
if it were evidence.

Run after `app.seed`, then rebuild the concept edges — discovery ranks on
`menu_item_taste_edges` and an unbuilt index means no results:

    python -m app.seed_discovery
    python -m app.taste.build
"""

from __future__ import annotations

import asyncio
import json
from datetime import time
from pathlib import Path

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models.menu import MenuCategory, MenuItem
from app.models.restaurant import Restaurant

FIXTURE_DIR = Path(__file__).resolve().parents[1] / "fixtures" / "restaurants"


def _parse_hhmm(value: str | None) -> time | None:
    """"18:30" -> time(18, 30). Anything unparseable stays NULL.

    NULL is treated as always-open by `app/orders/admission.py`, which is the
    safe direction: a bad string in a fixture must not silently close a
    restaurant that discovery would otherwise show.
    """
    if not value:
        return None
    try:
        hh, mm = value.strip().split(":")
        return time(int(hh), int(mm))
    except (ValueError, AttributeError):
        return None


def load_fixtures() -> list[dict]:
    if not FIXTURE_DIR.is_dir():
        raise FileNotFoundError(f"no fixture directory at {FIXTURE_DIR}")
    rows = [json.loads(p.read_text()) for p in sorted(FIXTURE_DIR.glob("*.json"))]
    if not rows:
        raise FileNotFoundError(f"no fixtures in {FIXTURE_DIR}")
    return rows


async def seed_discovery(reset: bool = False) -> None:
    fixtures = load_fixtures()
    created, touched_items = 0, 0

    async with SessionLocal() as db:
        for data in fixtures:
            slug = data["restaurant_id"]

            restaurant = (
                await db.execute(
                    select(Restaurant).where(Restaurant.slug == slug)
                )
            ).scalar_one_or_none()

            fresh = restaurant is None
            if restaurant is None:
                restaurant = Restaurant(slug=slug)
                db.add(restaurant)
                created += 1

            if fresh or reset:
                restaurant.name = data["name"]
                restaurant.cuisine = data.get("cuisine")
                restaurant.hours = data.get("hours")
                restaurant.delivery_area = data.get("delivery_area")
                restaurant.delivery_fee_paise = data["delivery_fee_paise"]
                restaurant.min_order_paise = data["min_order_paise"]
                restaurant.tax_rate = data["tax_rate"]
                restaurant.prep_time_minutes = data["prep_time_minutes"]
                restaurant.opens_at = _parse_hhmm(data.get("opens_at"))
                restaurant.closes_at = _parse_hhmm(data.get("closes_at"))
                restaurant.latitude = data.get("latitude")
                restaurant.longitude = data.get("longitude")
                restaurant.whatsapp_phone = data.get("whatsapp_phone")

            # Rule 1: forced, every run, regardless of `reset` or fixture content.
            restaurant.is_demo = True
            await db.flush()

            for c_index, cat in enumerate(data["categories"]):
                category = (
                    await db.execute(
                        select(MenuCategory).where(
                            MenuCategory.restaurant_id == restaurant.id,
                            MenuCategory.slug == cat["id"],
                        )
                    )
                ).scalar_one_or_none()

                fresh_category = category is None
                if category is None:
                    category = MenuCategory(
                        restaurant_id=restaurant.id, slug=cat["id"]
                    )
                    db.add(category)

                if fresh_category or reset:
                    category.title = cat["title"]
                    category.sort_order = c_index
                await db.flush()

                for i_index, raw in enumerate(cat["items"]):
                    item = (
                        await db.execute(
                            select(MenuItem).where(
                                MenuItem.restaurant_id == restaurant.id,
                                MenuItem.slug == raw["id"],
                            )
                        )
                    ).scalar_one_or_none()

                    fresh_item = item is None
                    if item is None:
                        item = MenuItem(
                            restaurant_id=restaurant.id,
                            category_id=category.id,
                            slug=raw["id"],
                        )
                        db.add(item)
                        touched_items += 1

                    if fresh_item or reset:
                        item.category_id = category.id
                        item.name = raw["name"]
                        item.price_paise = raw["price_paise"]
                        item.description = raw.get("description")
                        item.veg = raw.get("veg", True)
                        item.spice = raw.get("spice")
                        item.popular = raw.get("popular", False)
                        item.customizable = raw.get("customizable", [])
                        item.sort_order = i_index
                        # Left empty on purpose — see the module docstring.
                        item.ingredients = []
                        item.tags = []

        await db.commit()

        total = len(
            (
                await db.execute(
                    select(Restaurant).where(Restaurant.is_demo.is_(True))
                )
            ).scalars().all()
        )

    mode = "reset — fixtures forced over existing rows" if reset else "create-only"
    print(
        f"\nSeeded discovery: {created} new restaurant(s), "
        f"{touched_items} new menu item(s) ({mode})."
    )
    print(f"{total} demo restaurant(s) now present.")
    print("\nNext: python -m app.taste.build   # discovery ranks on concept edges")


if __name__ == "__main__":
    import sys

    force = "--reset" in sys.argv[1:]
    if force:
        print("RESET: existing rows will be overwritten from the fixtures.\n")
    asyncio.run(seed_discovery(reset=force))
