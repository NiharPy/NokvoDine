"""The menu-import state machine, and the only path from a PDF to `menu_items`.

ONE SERVICE, TWO ROUTERS. A restaurant's own console reaches this through
`app/api/menu.py`, scoped by `RestaurantId`; a NOKVO rep reaches it through
`app/api/admin.py`, with the restaurant id in the path behind
`require_superadmin`. Those two families must never blur —
`tests/api/test_route_authz.py` fails the build if they do — so the logic lives
here and both routers are thin. Same split as `OnboardingService`.

THE LINE THIS MODULE GUARDS. Everything up to `publish()` is a proposal:
`menu_imports` and `menu_import_items` are invisible to diners, to discovery,
to the catalog and to orders. `publish()` is the only method that writes a
`MenuItem`, and it refuses to write one nobody accepted or one whose price a
machine could not read. README §5 says pricing is deterministic code and
nowhere else; this is where that rule is enforced rather than described.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.menu.extract import MenuExtractor, ProposedDish
from app.menu.pdf import PdfUnreadable, read_pages
from app.menu.slugs import unique_slug
from app.models.menu import MenuCategory, MenuItem
from app.models.menu_import import (
    ImportStatus,
    ItemDecision,
    MenuImport,
    MenuImportItem,
)

log = logging.getLogger("nokvo.menu.importer")

#: An extraction still running after this was interrupted — a deploy, a crash.
#: The PDF is not stored, so it cannot be resumed; the sweep says so plainly
#: rather than leaving a row that looks like it is still working.
STALE_AFTER = timedelta(minutes=15)


def _now() -> datetime:
    return datetime.now(UTC)


class ImportError_(RuntimeError):
    """Something the caller can act on. The message reaches a person."""


class MenuImporter:
    def __init__(
        self, db: AsyncSession, extractor: MenuExtractor | None = None
    ) -> None:
        self._db = db
        self._extractor = extractor or MenuExtractor()

    # ------------------------------------------------------------------ read
    async def get(self, import_id: int, restaurant_id: int) -> MenuImport | None:
        """One import, scoped to its restaurant.

        THE SCOPE IS IN THE QUERY, not checked afterwards. A caller that fetches
        by id and compares `restaurant_id` in Python is one early return away
        from a cross-tenant read; a WHERE clause cannot be forgotten halfway.
        """
        return (
            await self._db.execute(
                select(MenuImport).where(
                    MenuImport.id == import_id,
                    MenuImport.restaurant_id == restaurant_id,
                )
            )
        ).scalar_one_or_none()

    async def items(self, import_id: int) -> list[MenuImportItem]:
        return list(
            (
                await self._db.execute(
                    select(MenuImportItem)
                    .where(MenuImportItem.import_id == import_id)
                    .order_by(MenuImportItem.sort_order, MenuImportItem.id)
                )
            )
            .scalars()
            .all()
        )

    async def recent(self, restaurant_id: int, limit: int = 10) -> list[MenuImport]:
        return list(
            (
                await self._db.execute(
                    select(MenuImport)
                    .where(MenuImport.restaurant_id == restaurant_id)
                    .order_by(MenuImport.created_at.desc())
                    .limit(limit)
                )
            )
            .scalars()
            .all()
        )

    # ---------------------------------------------------------------- create
    async def start(
        self, restaurant_id: int, filename: str, user_id: int | None
    ) -> MenuImport:
        """Record the upload. COMMITS, so the row exists before extraction.

        Committed first on purpose: extraction is the slow, failure-prone half,
        and a row that exists is a row the console can show a status for. The
        alternative — one transaction around upload and extraction — means a
        model timeout leaves the rep looking at a spinner with nothing behind
        it.
        """
        record = MenuImport(
            restaurant_id=restaurant_id,
            filename=filename[:255],
            status=ImportStatus.uploaded,
            created_by_user_id=user_id,
        )
        self._db.add(record)
        await self._db.commit()
        await self._db.refresh(record)
        return record

    async def extract(self, record: MenuImport, data: bytes) -> MenuImport:
        """Read the PDF and store proposals. COMMITS at every transition.

        `data` is passed in rather than fetched: the PDF is never stored, so
        this is the only moment it exists. See `app/models/menu_import.py` for
        why a world-readable container is the wrong home for a document
        carrying an owner's phone number and address.

        Never raises for content reasons. A menu that cannot be read is a
        `failed` row with a sentence a rep can act on, because the caller is a
        background task and an exception there reaches nobody.
        """
        record.status = ImportStatus.extracting
        await self._db.commit()

        try:
            pages = read_pages(data)
        except PdfUnreadable as exc:
            return await self._fail(record, str(exc))
        except Exception:  # noqa: BLE001 - a parser crash is still a failed import
            log.exception("menu import %s: unreadable pdf", record.id)
            return await self._fail(
                record, "That PDF could not be read. Please try another export."
            )

        record.page_count = len(pages)
        await self._db.commit()

        dishes = await self._extractor.pages(pages)
        if not dishes:
            return await self._fail(
                record,
                "We read the PDF but couldn't find any dishes in it. It may be a "
                "cover page or a photo of a menu rather than the menu itself.",
            )

        self._db.add_all(
            [self._row(record, dish, order) for order, dish in enumerate(dishes)]
        )
        record.status = ImportStatus.ready
        record.last_error = None
        await self._db.commit()
        await self._db.refresh(record)
        log.info(
            "menu import %s: %s dishes proposed from %s pages",
            record.id, len(dishes), record.page_count,
        )
        return record

    @staticmethod
    def _row(
        record: MenuImport, dish: ProposedDish, order: int
    ) -> MenuImportItem:
        return MenuImportItem(
            import_id=record.id,
            restaurant_id=record.restaurant_id,
            category_title=dish.category_title,
            name=dish.name,
            description=dish.description,
            price_paise=dish.price_paise,
            veg=dish.veg,
            page=dish.page,
            source_text=dish.source_text,
            sort_order=order,
        )

    async def _fail(self, record: MenuImport, message: str) -> MenuImport:
        record.status = ImportStatus.failed
        record.last_error = message[:500]
        await self._db.commit()
        await self._db.refresh(record)
        return record

    # ---------------------------------------------------------------- review
    async def decide(
        self,
        item: MenuImportItem,
        *,
        decision: ItemDecision | None = None,
        **edits: object,
    ) -> MenuImportItem:
        """Apply a reviewer's edit and/or verdict to one proposed dish.

        Edits and the verdict travel together because they arrive together: a
        reviewer fixes a price and accepts the row in one gesture, and two
        round trips would let the second fail after the first succeeded.
        """
        for field, value in edits.items():
            if value is not None:
                setattr(item, field, value)
        if decision is not None:
            item.decision = decision
        await self._db.commit()
        await self._db.refresh(item)
        return item

    async def decide_all(
        self, import_id: int, decision: ItemDecision, *, only_priced: bool = False
    ) -> int:
        """One verdict across every proposal. Returns how many moved.

        `accept all` is the common case for a clean extraction, and asking a
        rep to tick sixty rows one at a time is how a menu ends up half
        imported. `only_priced` exists because the rows without a price cannot
        be published anyway — accepting them just moves the refusal from here
        to `publish`, where it is a wall of names instead of a visible gap.
        """
        moved = 0
        for item in await self.items(import_id):
            if only_priced and item.price_paise is None:
                continue
            if item.decision is not decision:
                item.decision = decision
                moved += 1
        if moved:
            await self._db.commit()
        return moved

    # --------------------------------------------------------------- publish
    async def publish(self, record: MenuImport) -> tuple[int, int]:
        """Turn accepted proposals into real menu rows. ONE TRANSACTION.

        Returns (categories created, dishes created).

        THREE REFUSALS, and each is the money rule or the review rule showing
        up as code rather than as a comment:

        * an import that is not `ready` publishes nothing — a `failed` or
          already-`published` row has no accepted proposals to trust;
        * a `pending` row is never published. Nobody looked at it, and a dish
          nobody looked at must not become a dish a diner can order;
        * an accepted row with a NULL price is refused BY NAME. The extractor
          leaves a price null precisely when it could not read one, so
          publishing it would mean inventing the one number this whole module
          exists to protect.
        """
        if record.status is not ImportStatus.ready:
            raise ImportError_(
                "This import is not ready to publish."
                if record.status is not ImportStatus.published
                else "This import has already been published."
            )

        accepted = [
            item for item in await self.items(record.id)
            if item.decision is ItemDecision.accepted
        ]
        if not accepted:
            raise ImportError_(
                "Nothing has been accepted yet. Tick the dishes you want to add."
            )

        missing = [item.name for item in accepted if item.price_paise is None]
        if missing:
            raise ImportError_(
                "These dishes still need a price: " + ", ".join(missing[:5])
                + ("…" if len(missing) > 5 else "")
            )

        rid = record.restaurant_id
        # The count comes back from `_categories` rather than being derived
        # afterwards: it flushes, so by the time it returns every category has
        # an id and "which of these are new" is no longer answerable.
        categories, created_categories = await self._categories(rid, accepted)

        for item in accepted:
            category = categories[item.category_title]
            self._db.add(
                MenuItem(
                    category_id=category.id,
                    restaurant_id=rid,
                    slug=await unique_slug(self._db, MenuItem, item.name, rid),
                    name=item.name,
                    price_paise=item.price_paise,
                    description=item.description,
                    veg=item.veg,
                    spice=item.spice,
                    sort_order=item.sort_order,
                )
            )

        record.status = ImportStatus.published
        record.published_at = _now()
        await self._db.commit()
        log.info(
            "menu import %s published: %s dishes into restaurant %s",
            record.id, len(accepted), rid,
        )
        return created_categories, len(accepted)

    async def _categories(
        self, rid: int, accepted: list[MenuImportItem]
    ) -> tuple[dict[str, MenuCategory], int]:
        """Existing categories by title, creating the ones the menu needs.

        MATCHED ON TITLE, CASE-INSENSITIVELY, so a second import of the same
        menu adds dishes to "Starters" rather than creating "starters" beside
        it. Slugs still come from `unique_slug`, so two genuinely different
        titles can never collide on the `(restaurant_id, slug)` constraint.
        """
        existing = list(
            (
                await self._db.execute(
                    select(MenuCategory).where(MenuCategory.restaurant_id == rid)
                )
            )
            .scalars()
            .all()
        )
        by_title = {c.title.strip().lower(): c for c in existing}

        out: dict[str, MenuCategory] = {}
        created = 0
        next_order = max((c.sort_order for c in existing), default=-1) + 1

        for item in accepted:
            title = item.category_title
            if title in out:
                continue
            found = by_title.get(title.strip().lower())
            if found is None:
                found = MenuCategory(
                    restaurant_id=rid,
                    slug=await unique_slug(self._db, MenuCategory, title, rid),
                    title=title,
                    sort_order=next_order,
                )
                next_order += 1
                created += 1
                self._db.add(found)
                by_title[title.strip().lower()] = found
            out[title] = found

        # Flushed so every category has an id before the dishes reference it.
        await self._db.flush()
        return out, created

    # ---------------------------------------------------------------- delete
    async def discard(self, record: MenuImport) -> None:
        """Throw an import away. Cascades to its proposals."""
        await self._db.delete(record)
        await self._db.commit()

    # ----------------------------------------------------------------- sweep
    async def sweep_stalled(self) -> int:
        """Fail imports whose extraction was interrupted.

        The PDF is not stored, so there is nothing to resume — the honest
        outcome is `failed` with an instruction, not a row that sits in
        `extracting` forever looking like work in progress. Same reasoning as
        `OnboardingReconciler`: a durable row must never be left describing a
        process that is no longer running.
        """
        cutoff = _now() - STALE_AFTER
        stalled = list(
            (
                await self._db.execute(
                    select(MenuImport).where(
                        MenuImport.status == ImportStatus.extracting,
                        MenuImport.created_at < cutoff,
                    )
                )
            )
            .scalars()
            .all()
        )
        for record in stalled:
            record.status = ImportStatus.failed
            record.last_error = (
                "Reading this menu was interrupted. Please upload the PDF again."
            )
        if stalled:
            await self._db.commit()
            log.warning("menu import sweep: failed %s stalled imports", len(stalled))
        return len(stalled)
