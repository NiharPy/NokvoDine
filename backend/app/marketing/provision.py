"""Submit and re-read marketing templates from the command line.

    python -m app.marketing.provision            # every live tenant
    python -m app.marketing.provision 1          # one restaurant

⚠️ **THIS EXISTS BECAUSE `activate()` HAS ALREADY RUN FOR EVERY RESTAURANT
CURRENTLY LIVE.** Templates are submitted at go-live, which does nothing for a
tenant that went live before the feature existed — the same gap
`app/onboarding/flows.py:repair` was written for, and the same answer. Without
it the pilot restaurant would have a Marketing page that can never send
anything, and no way to find out why.

Idempotent, and safe to run repeatedly: an approved template is reported rather
than resubmitted, and a pending one is simply re-read.
"""

from __future__ import annotations

import asyncio
import sys

from sqlalchemy import select

from app.core.db import SessionLocal
from app.marketing.service import ensure_templates, refresh
from app.marketing.templates import BY_KEY
from app.models.restaurant import Restaurant
from app.models.whatsapp import ConnectionStatus, WhatsAppAccount


async def _targets(db, only: int | None) -> list[Restaurant]:
    query = select(Restaurant).order_by(Restaurant.id)
    if only is not None:
        query = query.where(Restaurant.id == only)
    else:
        # Live accounts only. A restaurant that has not connected a number has
        # no WABA to carry a template, and submitting for it would print a
        # confusing "skipped" for every row.
        query = query.where(
            Restaurant.id.in_(
                select(WhatsAppAccount.restaurant_id).where(
                    WhatsAppAccount.status == ConnectionStatus.live
                )
            )
        )
    return list((await db.execute(query)).scalars())


async def _run(only: int | None) -> int:
    async with SessionLocal() as db:
        restaurants = await _targets(db, only)
        if not restaurants:
            print("no matching restaurants")
            return 1

        worst = 0
        for restaurant in restaurants:
            print(f"\nrestaurant {restaurant.id} — {restaurant.name}")
            rows = await ensure_templates(db, restaurant.id)
            if not rows:
                print("  no Meta Cloud sender; nothing submitted")
                worst = max(worst, 1)
                continue
            # Read back rather than trusting what submission returned. README §2
            # on reading a write back, and a template can change status between
            # the two calls anyway.
            rows = await refresh(db, restaurant.id)
            for row in sorted(rows, key=lambda r: r.shape_key):
                shape = BY_KEY.get(row.shape_key)
                label = shape.label if shape else f"{row.shape_key} (retired)"
                note = f" — {row.rejection_reason}" if row.rejection_reason else ""
                print(f"  {label:<18} {row.status}{note}")
                if row.status != "APPROVED":
                    worst = max(worst, 1)
        print()
        return worst


def main(argv: list[str]) -> int:
    only: int | None = None
    if len(argv) > 1:
        if not argv[1].isdigit():
            print(f"not a restaurant id: {argv[1]!r}")
            return 2
        only = int(argv[1])
    # ⚠️ NON-ZERO WHEN ANYTHING IS NOT APPROVED, so this can gate a deploy or a
    # pilot checklist. "Submitted" is not "sendable" and the exit code says so.
    return asyncio.run(_run(only))


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
