"""Keeping a restaurant's catalog equal to its menu.

A DIFF, NOT A REPLAY. Three sets, computed per restaurant:

    desired  = menu_items that can be products (i.e. have a photo)
    actual   = catalog_products rows we believe are in the catalog
    create   = desired \\ actual
    update   = in both, content_hash differs
    delete   = actual \\ desired

`plan()` is pure — sets in, operations out, no database and no network — which
is what makes the interesting cases testable without either. `CatalogSync`
applies a plan and records the outcome.

WHY THE HASH IS NOT AN OPTIMISATION. Meta allows **100 catalog batch calls per
hour per catalog**. Re-pushing a hundred unchanged dishes because one price
moved would spend that budget on nothing, and the restaurant that edits its
menu ten times in an afternoon is exactly the one that would hit the wall.

WHY A FAILED ITEM IS NOT A FAILED SYNC. Meta returns HTTP 200 with per-item
validation errors, so a batch routinely half-succeeds. Each product's outcome
is recorded on its own row; the ones that worked are `synced` and the ones that
did not keep their old `content_hash` so the next pass retries them, and only
them.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.catalog.product import content_hash, excluded_reason, to_product
from app.catalog.provider import (
    CatalogError,
    CatalogProvider,
    Method,
    Operation,
)
from app.models.catalog import CatalogProduct, ProductState
from app.models.menu import MenuItem
from app.models.restaurant import Restaurant

log = logging.getLogger("nokvo.catalog.sync")


@dataclass
class SyncPlan:
    """What has to change, and what is deliberately left out."""

    operations: list[Operation] = field(default_factory=list)
    # retailer_id -> reason. Reported to the console so a restaurant can see
    # WHICH dishes are absent from its catalog and why, rather than being told
    # only that it is incomplete.
    excluded: dict[str, str] = field(default_factory=dict)
    # retailer_id -> the payload's hash, so a success can be recorded without
    # re-deriving it.
    hashes: dict[str, str] = field(default_factory=dict)
    # Products found in the catalog that the menu does not account for and that
    # we have no record of pushing. Tracked separately from ordinary deletes
    # because removing something we did not create is worth being able to see.
    foreign: set[str] = field(default_factory=set)

    @property
    def empty(self) -> bool:
        return not self.operations

    def counts(self) -> dict[str, int]:
        out = {"CREATE": 0, "UPDATE": 0, "DELETE": 0}
        for op in self.operations:
            out[op.method.value] += 1
        return out


def plan(
    restaurant: Restaurant,
    items: list[MenuItem],
    believed: dict[str, CatalogProduct],
    actual: set[str] | None = None,
) -> SyncPlan:
    """Compute the diff. Pure: no database, no network.

    `believed` is `catalog_products` — what we THINK the catalog holds.
    `actual` is what the provider says it holds, when we have asked.

    THE MENU IS THE ONLY SOURCE OF TRUTH FOR THE CATALOG. There is no catalog
    editor and there will not be one; a dish is changed by changing the menu.
    That makes this a one-way projection, and it has a consequence `believed`
    alone cannot deliver: a product in the catalog that the menu does not
    account for must be REMOVED, whether or not we put it there.

    Without `actual`, a product created by hand in Commerce Manager, or
    orphaned by a delete that failed after the catalog had already applied it,
    survives forever — orderable, at a price nobody set, for a dish the kitchen
    may not make. `believed` cannot see those, because we never recorded them.
    """
    result = SyncPlan()
    desired: set[str] = set()

    for item in items:
        reason = excluded_reason(item)
        if reason:
            # Recorded, not silently skipped. An excluded dish still needs a row
            # so the console can name it; it simply is not in `desired`, so the
            # delete branch below removes it from the catalog if it was there
            # before losing its photo.
            result.excluded[item.slug] = reason
            continue

        desired.add(item.slug)
        payload = to_product(item, restaurant)
        digest = content_hash(payload)
        result.hashes[item.slug] = digest

        existing = believed.get(item.slug)
        if existing is None or existing.state is not ProductState.synced:
            # CREATE whenever we do not believe the product is in the catalog —
            # including a retry after a rejection, and a dish that has just
            # gained its first photo. `allow_upsert` would make an UPDATE work
            # anyway, but leaning on that means assuming upsert semantics we
            # have NOT verified for Gupshup (README §37, Phase 0). Emitting the
            # operation that matches our actual belief keeps the adapter honest.
            #
            # It also means a rejected product is retried even though its hash
            # has not moved — nothing about the dish changes to make it move,
            # so a hash-only test would never attempt it again.
            result.operations.append(
                Operation(Method.create, item.slug, payload)
            )
        elif existing.content_hash != digest:
            result.operations.append(
                Operation(Method.update, item.slug, payload)
            )

    for retailer_id, row in believed.items():
        if retailer_id in desired:
            continue
        if row.state is ProductState.excluded_no_image and retailer_id in result.excluded:
            # Already known to be out, and already absent from the catalog.
            # Issuing a DELETE every pass would burn the hourly budget on a
            # dish that was never there.
            continue
        result.operations.append(Operation(Method.delete, retailer_id))

    # Products the catalog holds that neither the menu nor our own records
    # account for. Only computable when the provider has been asked, which is
    # why `actual` is optional and the reconcile pass is occasional rather than
    # every tick — listing a catalog costs a paged walk.
    if actual is not None:
        for retailer_id in sorted(actual - desired - set(believed)):
            result.foreign.add(retailer_id)
            result.operations.append(Operation(Method.delete, retailer_id))

    return result


class CatalogSync:
    """Applies a plan for one restaurant and records what happened."""

    def __init__(self, db: AsyncSession, provider: CatalogProvider) -> None:
        self._db = db
        self._provider = provider

    async def _believed(self, restaurant_id: int) -> dict[str, CatalogProduct]:
        rows = (
            (
                await self._db.execute(
                    select(CatalogProduct).where(
                        CatalogProduct.restaurant_id == restaurant_id
                    )
                )
            )
            .scalars()
            .all()
        )
        return {row.retailer_id: row for row in rows}

    async def _items(self, restaurant_id: int) -> list[MenuItem]:
        return list(
            (
                await self._db.execute(
                    select(MenuItem).where(MenuItem.restaurant_id == restaurant_id)
                )
            )
            .scalars()
            .all()
        )

    async def plan_for(
        self, restaurant: Restaurant, actual: set[str] | None = None
    ) -> SyncPlan:
        return plan(
            restaurant,
            await self._items(restaurant.id),
            await self._believed(restaurant.id),
            actual,
        )

    async def run(
        self, restaurant: Restaurant, catalog_id: str, *, reconcile: bool = False
    ) -> SyncPlan:
        """Bring the catalog into line with the menu. Returns what was attempted.

        `reconcile=True` first ASKS the provider what the catalog contains, so
        that products the menu does not account for are removed too. It costs a
        paged listing, so it is occasional rather than every tick — but it is
        the only thing that enforces "the menu is the only source of truth"
        against a catalog anyone could have touched.

        A listing that fails degrades to an ordinary sync rather than aborting:
        being unable to check for foreign products is not a reason to stop
        pushing the menu.
        """
        actual: set[str] | None = None
        if reconcile:
            try:
                actual = await self._provider.list_retailer_ids(catalog_id)
            except CatalogError as exc:
                log.warning(
                    "could not list catalog %s to reconcile: %s", catalog_id, exc
                )

        computed = await self.plan_for(restaurant, actual)
        if computed.foreign:
            log.warning(
                "catalog %s holds %d product(s) the menu does not account for; "
                "removing: %s",
                catalog_id, len(computed.foreign), sorted(computed.foreign),
            )
        believed = await self._believed(restaurant.id)
        items = {item.slug: item for item in await self._items(restaurant.id)}

        # Excluded dishes get a row even though nothing is pushed for them —
        # this is the data the console's "not in your catalog" list reads.
        for retailer_id, reason in computed.excluded.items():
            row = believed.get(retailer_id)
            if row is None:
                row = CatalogProduct(
                    restaurant_id=restaurant.id,
                    retailer_id=retailer_id,
                    menu_item_id=items[retailer_id].id if retailer_id in items else None,
                )
                self._db.add(row)
                believed[retailer_id] = row
            row.state = ProductState.excluded_no_image
            row.error = reason
            row.content_hash = None

        if computed.empty:
            await self._db.commit()
            return computed

        log.info(
            "catalog sync for restaurant %s: %s",
            restaurant.slug, computed.counts(),
        )

        try:
            results = await self._provider.apply(catalog_id, computed.operations)
        except CatalogError as exc:
            # The whole batch failed — transport, auth, rate limit. Nothing is
            # marked synced, so the next pass retries exactly the same diff.
            # Recorded on the touched rows so the console can show why.
            for op in computed.operations:
                row = believed.get(op.retailer_id)
                if row is not None:
                    row.state = ProductState.failed
                    row.error = str(exc)[:500]
            await self._db.commit()
            raise

        by_id = {r.retailer_id: r for r in results}
        now = datetime.now(UTC)

        for op in computed.operations:
            outcome = by_id.get(op.retailer_id)
            ok = outcome.ok if outcome else False

            if op.method is Method.delete:
                row = believed.get(op.retailer_id)
                if row is None:
                    # A foreign product: removed from the catalog, and there was
                    # never a row of ours to update. Nothing more to record.
                    continue
                if not ok:
                    row.state = ProductState.failed
                    row.error = (outcome.error if outcome else "no result returned")
                elif op.retailer_id in computed.excluded:
                    # Removed from the CATALOG but still on the MENU — a dish
                    # whose photo was deleted. The row has to survive, because
                    # it is the only thing that can tell the console WHICH
                    # dishes are missing from the catalog and why. Deleting it
                    # would make the absence unexplainable until the next pass
                    # happened to recreate the row.
                    row.state = ProductState.excluded_no_image
                    row.error = computed.excluded[op.retailer_id]
                    row.content_hash = None
                else:
                    # The dish is gone from the menu entirely, so the row's only
                    # job — remembering that a product existed — is done.
                    await self._db.delete(row)
                continue

            row = believed.get(op.retailer_id)
            if row is None:
                row = CatalogProduct(
                    restaurant_id=restaurant.id,
                    retailer_id=op.retailer_id,
                    menu_item_id=items[op.retailer_id].id
                    if op.retailer_id in items
                    else None,
                )
                self._db.add(row)
                believed[op.retailer_id] = row

            if ok:
                row.state = ProductState.synced
                # Recorded ONLY on success. A failed push keeping its old hash
                # is what makes the next pass retry it rather than conclude it
                # is up to date.
                row.content_hash = computed.hashes.get(op.retailer_id)
                row.error = None
                row.synced_at = now
            else:
                row.state = ProductState.rejected
                row.error = (outcome.error if outcome else "no result returned")[:500]

        await self._db.commit()
        return computed
