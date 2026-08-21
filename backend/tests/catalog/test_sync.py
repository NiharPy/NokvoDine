"""Catalog sync: the diff, and what it records.

The tests that matter most are the ones about NOT pushing — an unchanged menu
producing zero operations, and a failed item keeping its old hash so it retries.
Meta allows 100 catalog batch calls per hour per catalog, so a syncer that
re-pushes on every pass is not merely wasteful, it stops working.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.catalog.provider import (
    CatalogError,
    CatalogProvider,
    Method,
    OperationResult,
)
from app.catalog.sync import CatalogSync
from app.models.catalog import CatalogProduct, ProductState


class FakeProvider(CatalogProvider):
    """Records every batch, and can refuse chosen products or whole calls."""

    name = "fake"

    def __init__(self) -> None:
        self.batches: list[list] = []
        self.reject: dict[str, str] = {}
        self.raise_with: CatalogError | None = None
        self.present: set[str] = set()

    @property
    def configured(self) -> bool:
        return True

    async def apply(self, catalog_id, operations):
        if self.raise_with:
            raise self.raise_with
        self.batches.append(list(operations))
        return [
            OperationResult(
                retailer_id=op.retailer_id,
                ok=op.retailer_id not in self.reject,
                error=self.reject.get(op.retailer_id),
            )
            for op in operations
        ]

    async def list_retailer_ids(self, catalog_id):
        return set(self.present)

    # --- helpers for assertions
    @property
    def last(self):
        return self.batches[-1]

    def methods(self) -> dict[str, str]:
        return {op.retailer_id: op.method.value for op in self.last}


CATALOG = "cat-1"


async def rows(db, restaurant) -> dict[str, CatalogProduct]:
    found = (
        (
            await db.execute(
                select(CatalogProduct).where(
                    CatalogProduct.restaurant_id == restaurant.id
                )
            )
        )
        .scalars()
        .all()
    )
    return {r.retailer_id: r for r in found}


# ------------------------------------------------------------------- create


async def test_first_sync_creates_every_item_with_a_photo(db, restaurant, make_item):
    await make_item("chicken_biryani", "Chicken Biryani")
    await make_item("paneer_tikka", "Paneer Tikka", 28000)
    provider = FakeProvider()

    plan = await CatalogSync(db, provider).run(restaurant, CATALOG)

    assert plan.counts() == {"CREATE": 2, "UPDATE": 0, "DELETE": 0}
    stored = await rows(db, restaurant)
    assert set(stored) == {"chicken_biryani", "paneer_tikka"}
    assert all(r.state is ProductState.synced for r in stored.values())
    assert all(r.content_hash for r in stored.values())


async def test_an_unchanged_menu_pushes_nothing(db, restaurant, make_item):
    """The property the 100-calls-per-hour budget depends on."""
    await make_item("chicken_biryani", "Chicken Biryani")
    provider = FakeProvider()
    sync = CatalogSync(db, provider)

    await sync.run(restaurant, CATALOG)
    assert len(provider.batches) == 1

    second = await sync.run(restaurant, CATALOG)
    assert second.empty
    assert len(provider.batches) == 1, "an unchanged menu was pushed again"


# ------------------------------------------------------------------- update


async def test_a_price_change_updates_only_that_item(db, restaurant, make_item):
    item = await make_item("chicken_biryani", "Chicken Biryani", 32000)
    await make_item("paneer_tikka", "Paneer Tikka", 28000)
    provider = FakeProvider()
    sync = CatalogSync(db, provider)
    await sync.run(restaurant, CATALOG)

    item.price_paise = 35000
    await db.commit()

    plan = await sync.run(restaurant, CATALOG)

    assert plan.counts() == {"CREATE": 0, "UPDATE": 1, "DELETE": 0}
    assert provider.methods() == {"chicken_biryani": "UPDATE"}
    assert provider.last[0].data["price"] == "350.00 INR"


async def test_availability_change_syncs(db, restaurant, make_item):
    """Sold out has to reach the catalog — it is browsed without asking the bot."""
    item = await make_item("gulab_jamun", "Gulab Jamun", 9000)
    provider = FakeProvider()
    sync = CatalogSync(db, provider)
    await sync.run(restaurant, CATALOG)

    item.available = False
    await db.commit()
    await sync.run(restaurant, CATALOG)

    assert provider.last[0].data["availability"] == "out of stock"


# ------------------------------------------------------------------- delete


async def test_a_deleted_dish_is_removed_from_the_catalog(db, restaurant, make_item):
    """THE REASON `catalog_products` EXISTS.

    Once the menu row is gone nothing else in the database knows a product was
    ever pushed for it — and a deleted dish left in the catalog is a kitchen
    being asked for food it no longer makes.
    """
    item = await make_item("chicken_biryani", "Chicken Biryani")
    await make_item("paneer_tikka", "Paneer Tikka", 28000)
    provider = FakeProvider()
    sync = CatalogSync(db, provider)
    await sync.run(restaurant, CATALOG)

    await db.delete(item)
    await db.commit()

    plan = await sync.run(restaurant, CATALOG)

    assert plan.counts() == {"CREATE": 0, "UPDATE": 0, "DELETE": 1}
    assert provider.methods() == {"chicken_biryani": "DELETE"}
    assert "chicken_biryani" not in await rows(db, restaurant)


async def test_delete_carries_only_the_id(db, restaurant, make_item):
    item = await make_item("coke", "Coke", 4000)
    provider = FakeProvider()
    sync = CatalogSync(db, provider)
    await sync.run(restaurant, CATALOG)

    await db.delete(item)
    await db.commit()
    await sync.run(restaurant, CATALOG)

    op = provider.last[0]
    assert op.method is Method.delete
    assert op.data == {}


# ------------------------------------------------------------- no photo


async def test_an_item_without_a_photo_is_recorded_not_pushed(
    db, restaurant, make_item
):
    """The console's "not in your catalog" list reads these rows.

    An absent row could not name the dish, and "your catalog is incomplete"
    without a list is not actionable.
    """
    await make_item("chicken_biryani", "Chicken Biryani")
    await make_item("butter_naan", "Butter Naan", 6000, image=False)
    provider = FakeProvider()

    plan = await CatalogSync(db, provider).run(restaurant, CATALOG)

    assert plan.excluded == {"butter_naan": "no_image"}
    assert provider.methods() == {"chicken_biryani": "CREATE"}

    stored = await rows(db, restaurant)
    assert stored["butter_naan"].state is ProductState.excluded_no_image
    assert stored["butter_naan"].content_hash is None


async def test_losing_a_photo_removes_the_product(db, restaurant, make_item):
    """A synced dish whose photo is deleted has to leave the catalog — Meta
    requires image_link, so it can no longer be a valid product."""
    item = await make_item("chicken_biryani", "Chicken Biryani")
    provider = FakeProvider()
    sync = CatalogSync(db, provider)
    await sync.run(restaurant, CATALOG)

    item.image_url = None
    await db.commit()

    plan = await sync.run(restaurant, CATALOG)
    assert plan.counts()["DELETE"] == 1
    assert (await rows(db, restaurant))["chicken_biryani"].state is (
        ProductState.excluded_no_image
    )


async def test_a_photoless_dish_is_not_deleted_over_and_over(
    db, restaurant, make_item
):
    """It was never in the catalog; issuing a DELETE every pass would spend the
    hourly budget on a product that does not exist."""
    await make_item("butter_naan", "Butter Naan", 6000, image=False)
    provider = FakeProvider()
    sync = CatalogSync(db, provider)

    await sync.run(restaurant, CATALOG)
    await sync.run(restaurant, CATALOG)

    assert provider.batches == [], "a dish that was never pushed was deleted"


async def test_adding_a_photo_brings_the_dish_in(db, restaurant, make_item):
    item = await make_item("butter_naan", "Butter Naan", 6000, image=False)
    provider = FakeProvider()
    sync = CatalogSync(db, provider)
    await sync.run(restaurant, CATALOG)

    item.image_url = "https://nokvodine.blob.core.windows.net/menu-images/naan.jpg"
    await db.commit()

    plan = await sync.run(restaurant, CATALOG)
    assert plan.counts()["CREATE"] == 1
    assert (await rows(db, restaurant))["butter_naan"].state is ProductState.synced


# ------------------------------------------------------------------ failures


async def test_a_rejected_item_keeps_its_old_hash_and_retries(
    db, restaurant, make_item
):
    """Meta returns HTTP 200 with per-item errors, so a batch half-succeeds.

    Recording the hash on a rejected item would mark it up to date, and nothing
    about the dish changes to move the hash — so it would never be attempted
    again.
    """
    await make_item("chicken_biryani", "Chicken Biryani")
    await make_item("paneer_tikka", "Paneer Tikka", 28000)
    provider = FakeProvider()
    provider.reject = {"paneer_tikka": "image could not be fetched"}
    sync = CatalogSync(db, provider)

    await sync.run(restaurant, CATALOG)

    stored = await rows(db, restaurant)
    assert stored["chicken_biryani"].state is ProductState.synced
    assert stored["paneer_tikka"].state is ProductState.rejected
    assert stored["paneer_tikka"].content_hash is None
    assert "image could not be fetched" in stored["paneer_tikka"].error

    # Next pass retries the rejected one, and only it.
    provider.reject = {}
    plan = await sync.run(restaurant, CATALOG)
    # CREATE, not UPDATE: Meta refused it, so it is not in the catalog and the
    # operation should say so rather than rely on upsert.
    assert provider.methods() == {"paneer_tikka": "CREATE"}
    assert plan.counts()["CREATE"] == 1
    assert (await rows(db, restaurant))["paneer_tikka"].state is ProductState.synced


async def test_a_whole_batch_failure_marks_rows_and_re_raises(
    db, restaurant, make_item
):
    """Transport, auth or rate limit. Nothing may be marked synced."""
    await make_item("chicken_biryani", "Chicken Biryani")
    provider = FakeProvider()
    provider.raise_with = CatalogError("429 rate limited")
    sync = CatalogSync(db, provider)

    with pytest.raises(CatalogError):
        await sync.run(restaurant, CATALOG)

    # The row exists but is not synced, so the next pass retries the same diff.
    stored = await rows(db, restaurant)
    assert stored == {} or stored["chicken_biryani"].state is not ProductState.synced


async def test_a_failed_first_push_retries_rather_than_looking_current(
    db, restaurant, make_item
):
    await make_item("chicken_biryani", "Chicken Biryani")
    provider = FakeProvider()
    provider.reject = {"chicken_biryani": "temporary"}
    sync = CatalogSync(db, provider)
    await sync.run(restaurant, CATALOG)

    provider.reject = {}
    plan = await sync.run(restaurant, CATALOG)
    assert not plan.empty, "a rejected item was treated as up to date"


# ------------------------------------------------------------------ tenancy


async def test_sync_never_reaches_another_restaurants_menu(
    db, restaurant, make_item, sessions
):
    """`plan()` is scoped by restaurant_id, and one catalog belongs to one WABA."""
    from app.models.menu import MenuCategory, MenuItem
    from app.models.restaurant import Restaurant

    other = Restaurant(slug="pizza_cartel", name="Pizza Cartel", tax_rate=0.05)
    db.add(other)
    await db.commit()
    await db.refresh(other)
    category = MenuCategory(restaurant_id=other.id, slug="mains", title="Mains")
    db.add(category)
    await db.commit()
    await db.refresh(category)
    db.add(
        MenuItem(
            category_id=category.id,
            restaurant_id=other.id,
            slug="margherita",
            name="Margherita",
            price_paise=45000,
            image_url="https://example.invalid/m.jpg",
        )
    )
    await make_item("chicken_biryani", "Chicken Biryani")
    await db.commit()

    provider = FakeProvider()
    await CatalogSync(db, provider).run(restaurant, CATALOG)

    assert set(provider.methods()) == {"chicken_biryani"}
    assert "margherita" not in provider.methods()


# ------------------------------------------------- the menu is the only source
#
# There is no catalog editor and there will not be one. A dish is changed by
# changing the menu, which makes sync a one-way projection — and means anything
# in the catalog the menu does not account for has to go, however it got there.


async def test_a_product_we_never_pushed_is_removed(db, restaurant, make_item):
    """Added by hand in Commerce Manager, or left by a previous integration.

    `catalog_products` cannot see it — we have no record of pushing it — so
    only a reconcile against the provider's own listing finds it. Left alone it
    stays orderable, at a price nobody set, for a dish the kitchen may not make.
    """
    await make_item("chicken_biryani", "Chicken Biryani")
    provider = FakeProvider()
    provider.present = {"chicken_biryani", "mystery_dish", "old_integration_item"}

    plan = await CatalogSync(db, provider).run(restaurant, CATALOG, reconcile=True)

    assert plan.foreign == {"mystery_dish", "old_integration_item"}
    assert provider.methods()["mystery_dish"] == "DELETE"
    assert provider.methods()["old_integration_item"] == "DELETE"
    # The real dish is created, not deleted.
    assert provider.methods()["chicken_biryani"] == "CREATE"


async def test_without_reconcile_foreign_products_are_not_touched(
    db, restaurant, make_item
):
    """The listing costs a paged walk, so it is occasional. An ordinary tick
    must not delete things it has not looked for."""
    await make_item("chicken_biryani", "Chicken Biryani")
    provider = FakeProvider()
    provider.present = {"mystery_dish"}

    plan = await CatalogSync(db, provider).run(restaurant, CATALOG)

    assert plan.foreign == set()
    assert "mystery_dish" not in provider.methods()


async def test_a_failed_listing_degrades_to_an_ordinary_sync(
    db, restaurant, make_item, monkeypatch
):
    """Being unable to check for foreign products is not a reason to stop
    pushing the menu."""
    await make_item("chicken_biryani", "Chicken Biryani")
    provider = FakeProvider()

    async def _boom(catalog_id):
        raise CatalogError("listing unavailable")

    provider.list_retailer_ids = _boom

    plan = await CatalogSync(db, provider).run(restaurant, CATALOG, reconcile=True)

    assert plan.foreign == set()
    assert provider.methods() == {"chicken_biryani": "CREATE"}


async def test_reconcile_does_not_delete_a_dish_it_just_created(
    db, restaurant, make_item
):
    """The obvious way to get this wrong: `actual` is read BEFORE the push, so
    a brand-new dish is absent from it and must not be mistaken for foreign."""
    await make_item("chicken_biryani", "Chicken Biryani")
    provider = FakeProvider()
    provider.present = set()  # catalog is empty before this run

    plan = await CatalogSync(db, provider).run(restaurant, CATALOG, reconcile=True)

    assert plan.foreign == set()
    assert plan.counts() == {"CREATE": 1, "UPDATE": 0, "DELETE": 0}
