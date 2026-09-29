"""Set which ways a restaurant will hand food over, from a terminal.

    python -m app.fulfilment status
    python -m app.fulfilment set <restaurant_id> delivery_only|takeaway_only|both

⚠️ **THIS EXISTS BECAUSE THE CONSOLE CANNOT DO IT YET.** `PATCH
/api/delivery/fulfilment` is the real control and the Settings page will call it;
until it does, turning takeaway on for a restaurant would otherwise mean an
UPDATE typed by hand against production, which is the thing `scripts/with-db.sh`
was written to stop being normal.

⚠️ **AND IT IS THE SAME TRUST BOUNDARY `app/mfa.py` AND `app/promote.py` NAME:**
whoever can run this can already read every row directly, so the CLI grants
nothing they did not have. What it grants is a spelling that cannot be
mistyped — an enum value the module validates before it writes, rather than a
string going straight into an UPDATE.

Run it the way every other database tool here is run:

    scripts/with-db.sh nokvo_prod .venv/bin/python -m app.fulfilment status
"""

from __future__ import annotations

import asyncio
import sys

from sqlalchemy import select

from app.core.db import SessionLocal
from app.models.restaurant import FulfilmentModes, Restaurant


async def status(db) -> int:
    """Every restaurant and what it currently offers. Changes nothing."""
    rows = (
        await db.execute(select(Restaurant).order_by(Restaurant.id))
    ).scalars().all()
    if not rows:
        print("No restaurants.")
        return 0

    for r in rows:
        modes = r.fulfilment_modes
        # ⚠️ NAMED, NOT JUST PRINTED, AND THE NAME MOVED WITH THE DEFAULT.
        # Until README §179 `delivery_only` was the value every row was
        # migrated to, so it meant "nobody has chosen yet". The default is now
        # `both`, which inverts that: an unchanged row is one that ASKS, and
        # `delivery_only` means either a deliberate choice or a kitchen
        # onboarded before §179. The column does not record which, so this
        # does not guess — a list that invented the distinction would be
        # believed, which is how §177 happened.
        if modes is FulfilmentModes.both:
            note = "  (default — the greeting asks here)"
        elif modes is FulfilmentModes.delivery_only:
            note = "  (no collection — chosen, or onboarded before §179)"
        else:
            note = ""
        print(f"  {r.id:>4}  {r.name[:40]:<40} {modes.value}{note}")
    return 0


async def set_modes(db, restaurant_id: int, value: str) -> int:
    try:
        modes = FulfilmentModes(value)
    except ValueError:
        print(
            f"refused: {value!r} is not a fulfilment mode. "
            f"One of: {', '.join(m.value for m in FulfilmentModes)}",
            file=sys.stderr,
        )
        return 1

    restaurant = await db.get(Restaurant, restaurant_id)
    if restaurant is None:
        print(f"refused: no restaurant {restaurant_id}", file=sys.stderr)
        return 1

    before = restaurant.fulfilment_modes
    if before is modes:
        print(f"{restaurant.name} already offers {modes.value}. Nothing to do.")
        return 0

    restaurant.fulfilment_modes = modes
    await db.commit()
    print(f"{restaurant.name}: {before.value} -> {modes.value}")

    # ⚠️ SAID OUT LOUD, BECAUSE IT IS THE WHOLE EFFECT. The column is not a
    # feature flag — it decides whether a diner is ASKED. `both` puts two
    # buttons on the cart where there was one; the other two ask nothing.
    if modes is FulfilmentModes.both:
        print("  Diners here now choose: Deliver to me / I'll collect.")
    elif modes is FulfilmentModes.takeaway_only:
        print("  Diners here are no longer offered delivery at all.")
    else:
        print("  Diners here are no longer offered collection.")
    return 0


async def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0

    async with SessionLocal() as db:
        if argv[0] == "status":
            return await status(db)
        if argv[0] == "set" and len(argv) == 3 and argv[1].isdigit():
            return await set_modes(db, int(argv[1]), argv[2])

    print(__doc__, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
