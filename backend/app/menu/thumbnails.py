"""Backfilling dish thumbnails for the dine-in Flow's menu picker (§191).

⚠️ **A SEPARATE, RE-RUNNABLE STEP RATHER THAN PART OF THE MIGRATION**, and
`e4b7c91d5a26` says why: the bytes live in object storage, not in Postgres, so
filling `menu_items.image_thumb_b64` means fetching every dish photograph over
the network and re-encoding it. A migration that makes HTTP calls is one that
fails halfway through on a flaky link and leaves a schema half-applied.

⚠️ **AND IT IS IDEMPOTENT, SO A FAILED RUN IS A RERUN AND NOT A REPAIR.** It
only ever looks at rows that have a photo and no thumbnail, so stopping it and
starting it again picks up where it left off. A dish whose thumbnail cannot be
built is left NULL and tried again next time — which is right for a transient
network failure and harmless for a genuinely unreadable image, because the only
cost of NULL is a menu row without a picture.

Run it after deploying §191, and again if `MAX_EDGE_PX` or the 100KB cap ever
moves:

    python -m app.menu.thumbnails            # every restaurant
    python -m app.menu.thumbnails --restaurant 7
"""

from __future__ import annotations

import argparse
import asyncio
import logging

import httpx
from sqlalchemy import select

from app.core.storage import thumbnail_b64
from app.models.menu import MenuItem

log = logging.getLogger("nokvo.menu.thumbnails")

#: One at a time, deliberately. This is a backfill nobody is waiting on, and the
#: object store is shared with the surface that serves diners their menu photos.
_TIMEOUT = httpx.Timeout(20.0)


async def backfill(db, restaurant_id: int | None = None) -> tuple[int, int]:
    """Fill in missing thumbnails. Returns (built, failed).

    ⚠️ **COMMITS PER DISH, NOT AT THE END.** A restaurant with two hundred
    photographs is several minutes of network, and a single transaction held
    open across it would be both a long lock and all-or-nothing — one unreadable
    image at dish 190 would discard 189 good thumbnails.
    """
    query = select(MenuItem).where(
        MenuItem.image_url.is_not(None), MenuItem.image_thumb_b64.is_(None)
    )
    if restaurant_id is not None:
        query = query.where(MenuItem.restaurant_id == restaurant_id)

    items = list((await db.execute(query)).scalars().all())
    built = failed = 0

    async with httpx.AsyncClient(timeout=_TIMEOUT) as client:
        for item in items:
            try:
                response = await client.get(str(item.image_url))
                response.raise_for_status()
                thumb = thumbnail_b64(response.content)
            except Exception:  # noqa: BLE001 — one dish must not stop the rest
                log.exception("could not fetch %s for dish %s", item.image_url, item.id)
                thumb = None

            if thumb is None:
                failed += 1
                continue
            item.image_thumb_b64 = thumb
            await db.commit()
            built += 1

    log.info("thumbnails: %s built, %s left for next time", built, failed)
    return built, failed


async def _main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--restaurant", type=int, default=None)
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO)
    from app.core.db import SessionLocal

    async with SessionLocal() as db:
        built, failed = await backfill(db, args.restaurant)
    print(f"{built} built, {failed} still without a thumbnail")


if __name__ == "__main__":
    asyncio.run(_main())
