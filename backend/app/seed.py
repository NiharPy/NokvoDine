"""Seed the demo restaurant, its menu, and a few demo orders.

    cd backend && .venv/bin/python -m app.seed            # create-only
    cd backend && .venv/bin/python -m app.seed --reset     # force menu.json

**Create-only by default.** The console owns this data: sections, prices,
photos and tags are all editable there, so a seed run fills in what is missing
and never touches a row that already exists. Until 2026-08-17 it overwrote
everything, which silently reverted every edit a restaurant had made.

`--reset` restores that force-overwrite behaviour, for deliberately rebuilding
the demo.

Demo orders are flagged `is_demo = true` so they can all be removed with
`DELETE FROM orders WHERE is_demo` once real WhatsApp orders start arriving.
Menu and restaurant rows are NOT flagged — they are the real menu.
"""

import asyncio
import json
import random
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import selectinload

from app.core.db import SessionLocal
from app.models import (
    MenuCategory,
    MenuItem,
    Order,
    OrderItem,
    OrderStatus,
    Restaurant,
    User,
)

MENU_PATH = Path(__file__).resolve().parents[2] / "menu.json"

DINERS = [
    ("919000000001", "Ananya"),
    ("919000000002", "Rahul"),
    ("919000000003", "Priya"),
    ("919000000004", "Vikram"),
    ("919000000005", "Meera"),
]

# Ingredients and tags, read off the descriptions already in menu.json.
#
# Macros are deliberately absent. Inventing calorie and protein figures for real
# dishes produces numbers that look authoritative and are simply made up —
# someone would eventually believe them. They stay null until a kitchen supplies
# real ones; the console shows a clear "not set" state.
ITEM_DETAIL: dict[str, dict[str, list[str]]] = {
    "paneer_tikka": {
        "ingredients": ["paneer", "yoghurt", "mint chutney", "bell pepper", "garam masala"],
        "tags": ["grilled", "smoky", "high protein"],
    },
    "chilli_mushroom": {
        "ingredients": ["mushroom", "bell pepper", "garlic", "soy sauce", "green chilli"],
        "tags": ["spicy", "tangy", "indo-chinese"],
    },
    "chicken_65": {
        "ingredients": ["chicken", "curry leaf", "red chilli", "ginger", "yoghurt"],
        "tags": ["spicy", "crispy", "hyderabadi"],
    },
    "paneer_butter_masala": {
        "ingredients": ["paneer", "tomato", "cashew", "butter", "cream"],
        "tags": ["creamy", "mild", "rich"],
    },
    "dal_makhani": {
        "ingredients": ["black lentils", "kidney beans", "butter", "cream", "tomato"],
        "tags": ["creamy", "slow cooked", "comfort"],
    },
    "veg_kolhapuri": {
        "ingredients": ["mixed vegetables", "coconut", "kolhapuri masala", "onion"],
        "tags": ["spicy", "fiery", "maharashtrian"],
    },
    "butter_chicken": {
        "ingredients": ["chicken", "tomato", "butter", "cream", "fenugreek"],
        "tags": ["creamy", "mild", "rich"],
    },
    "chicken_biryani": {
        "ingredients": ["basmati rice", "chicken", "saffron", "fried onion", "raita"],
        "tags": ["aromatic", "dum cooked", "one pot"],
    },
    "butter_naan": {
        "ingredients": ["refined flour", "yoghurt", "butter"],
        "tags": ["tandoor", "soft"],
    },
    "garlic_naan": {
        "ingredients": ["refined flour", "garlic", "coriander", "butter"],
        "tags": ["tandoor", "garlicky"],
    },
    "tandoori_roti": {
        "ingredients": ["whole wheat flour"],
        "tags": ["tandoor", "wholegrain"],
    },
    "gulab_jamun": {
        "ingredients": ["milk solids", "sugar syrup", "cardamom"],
        "tags": ["sweet", "warm", "classic"],
    },
    "phirni": {
        "ingredients": ["ground rice", "milk", "cardamom", "pistachio"],
        "tags": ["sweet", "chilled", "creamy"],
    },
}


def cart_totals(lines: list[dict], restaurant: Restaurant) -> dict[str, int]:
    """Mirror of agent.py:cart_totals — the one arithmetic for a bill.

    Integer paise, and the tax uses Decimal so the rounding matches the
    WhatsApp agent exactly rather than drifting by a paisa on float error.
    """
    subtotal = sum(line["price_paise"] * line["qty"] for line in lines)
    tax = int((Decimal(subtotal) * Decimal(restaurant.tax_rate)).to_integral_value())
    delivery = restaurant.delivery_fee_paise if lines else 0
    return {
        "subtotal": subtotal,
        "tax": tax,
        "delivery": delivery,
        "total": subtotal + tax + delivery,
    }


async def seed(reset: bool = False) -> None:
    """Fill in what's missing.

    Create-only by default: an existing row is left exactly as the console left
    it. `reset=True` restores the old behaviour and force-writes menu.json over
    everything, for deliberately rebuilding the demo.
    """
    data = json.loads(MENU_PATH.read_text())

    async with SessionLocal() as db:
        # ------------------------------------------------------ restaurant
        restaurant = (
            await db.execute(
                select(Restaurant).where(Restaurant.slug == data["restaurant_id"])
            )
        ).scalar_one_or_none()

        fresh_restaurant = restaurant is None
        if restaurant is None:
            restaurant = Restaurant(slug=data["restaurant_id"])
            db.add(restaurant)

        if fresh_restaurant or reset:
            restaurant.name = data["name"]
            restaurant.cuisine = data.get("cuisine")
            restaurant.hours = data.get("hours")
            restaurant.delivery_area = data.get("delivery_area")
            restaurant.delivery_fee_paise = data["delivery_fee_paise"]
            # ⚠️ THE ONE THE DEMO ACTUALLY BILLS (README §145/§146). Every
            # restaurant carries its own food, so `delivery_fee_paise` above is
            # the courier-mode number nothing reads any more — a demo seeded
            # without this charges nothing for delivery and shows a diner a
            # cart with no delivery line at all. Paise per kilometre.
            restaurant.self_delivery_per_km_paise = data.get(
                "self_delivery_per_km_paise"
            )
            restaurant.min_order_paise = data["min_order_paise"]
            restaurant.tax_rate = data["tax_rate"]
            restaurant.prep_time_minutes = data["prep_time_minutes"]
        await db.flush()

        # ------------------------------------------------------ menu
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

            # Only write to rows this run created. The console owns this data
            # now — a restaurant that renames a section or reorders the menu
            # must not have it silently reverted by the next seed run.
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

                # Same rule as categories: never overwrite an existing row.
                # Note this includes `category_id` — re-seeding must not drag an
                # item back out of a section the restaurant moved it into.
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

                    detail = ITEM_DETAIL.get(raw["id"], {})
                    item.ingredients = detail.get("ingredients", [])
                    item.tags = detail.get("tags", [])

        await db.flush()

        # ------------------------------------------------------ users
        # Signup can't ask which restaurant you belong to, so attach any
        # unassigned account to the demo one — otherwise the console 409s.
        unassigned = (
            await db.execute(select(User).where(User.restaurant_id.is_(None)))
        ).scalars().all()
        for user in unassigned:
            user.restaurant_id = restaurant.id
        if unassigned:
            print(f"  linked {len(unassigned)} user(s) to {restaurant.name}")

        # ------------------------------------------------------ demo orders
        existing_demo = (
            await db.execute(
                select(Order).where(
                    Order.restaurant_id == restaurant.id, Order.is_demo.is_(True)
                ).options(selectinload(Order.items))
            )
        ).scalars().all()

        if existing_demo:
            print(f"  {len(existing_demo)} demo order(s) already present — skipping")
        else:
            items = (
                await db.execute(
                    select(MenuItem).where(MenuItem.restaurant_id == restaurant.id)
                )
            ).scalars().all()

            rng = random.Random(20260817)  # fixed seed → reproducible demo data
            now = datetime.now(UTC)

            for n in range(8):
                chosen = rng.sample(items, rng.randint(2, 4))
                lines = [
                    {
                        "item": it,
                        "price_paise": it.price_paise,
                        "qty": rng.randint(1, 2),
                        "spice": rng.choice(["mild", "medium", "hot"])
                        if "spice" in (it.customizable or [])
                        else None,
                    }
                    for it in chosen
                ]
                totals = cart_totals(lines, restaurant)

                # Older orders completed, recent ones still new.
                completed = n >= 3
                created = now - timedelta(hours=n * 5 + 1)
                wa_id, diner_name = DINERS[n % len(DINERS)]

                order = Order(
                    restaurant_id=restaurant.id,
                    code="ND" + "".join(str(rng.randint(0, 9)) for _ in range(6)),
                    diner_wa_id=wa_id,
                    diner_name=diner_name,
                    status=OrderStatus.completed if completed else OrderStatus.new,
                    subtotal_paise=totals["subtotal"],
                    tax_paise=totals["tax"],
                    delivery_paise=totals["delivery"],
                    total_paise=totals["total"],
                    is_demo=True,
                    created_at=created,
                    completed_at=created + timedelta(minutes=35) if completed else None,
                )
                order.items = [
                    OrderItem(
                        menu_item_id=line["item"].id,
                        name=line["item"].name,
                        price_paise=line["price_paise"],
                        qty=line["qty"],
                        spice=line["spice"],
                    )
                    for line in lines
                ]
                db.add(order)

            print("  created 8 demo orders (5 completed, 3 new)")

        await db.commit()

        n_items = len(
            (
                await db.execute(
                    select(MenuItem).where(MenuItem.restaurant_id == restaurant.id)
                )
            ).scalars().all()
        )
        mode = "reset — menu.json forced over existing rows" if reset else "create-only"
        print(f"\nSeeded {restaurant.name}: {n_items} menu items ({mode}).")


if __name__ == "__main__":
    import sys

    force = "--reset" in sys.argv[1:]
    if force:
        print("RESET: existing menu rows will be overwritten from menu.json.\n")
    asyncio.run(seed(reset=force))
