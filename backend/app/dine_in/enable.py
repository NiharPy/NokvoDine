"""Turn table ordering on or off for one restaurant, from a terminal.

    python -m app.dine_in.enable status
    python -m app.dine_in.enable set <restaurant_id> on|off

⚠️ **THIS EXISTS BECAUSE NOTHING ELSE COULD WRITE THE COLUMN.** §190 added
`restaurants.dine_in_enabled` and §196 found the consequence: it is read in
`api/webhooks.py` and written **nowhere** — no console toggle, no API field, no
workflow task. A capability column with no mechanism to set it is a feature that
cannot be turned on, and the only remaining route was an UPDATE typed by hand
against production, which is the thing `scripts/with-db.sh` was written to stop
being normal.

Modelled on `app/fulfilment.py`, deliberately and closely: it is the same job on
a neighbouring column, and the same trust boundary `app/mfa.py` and
`app/promote.py` name — whoever can run this can already read every row
directly, so it grants nothing they did not have. What it grants is a spelling
that cannot be mistyped.

⚠️ **AND THE COLUMN ALONE DOES NOT MAKE DINE-IN WORK**, which is why `status`
reports four things and not one. A table scan reaches the Flow only when the
column is true AND `ordering_table_flow_enabled` is set AND the restaurant has a
`whatsapp_phone` for the QR to point at AND at least one active table to scan.
Printing only the boolean would produce exactly the report that makes someone
turn it on, see nothing happen, and go looking in the wrong place.

Run it the way every other database tool here is run:

    scripts/with-db.sh nokvo_prod .venv/bin/python -m app.dine_in.enable status
"""

from __future__ import annotations

import asyncio
import sys

from sqlalchemy import func, select

from app.core.config import settings
from app.core.db import SessionLocal
from app.models.restaurant import Restaurant
from app.models.table import RestaurantTable, TableSitting

#: What `set` accepts, and what it means. Not a bool parse: "0"/"1"/"true"/"no"
#: all read as plausible and a tool that guesses between them will eventually
#: guess wrong on a production row.
STATES = {"on": True, "off": False}


async def _counts(db, restaurant_id: int) -> tuple[int, int]:
    """(active tables, open sittings) for one restaurant."""
    tables = (
        await db.execute(
            select(func.count())
            .select_from(RestaurantTable)
            .where(
                RestaurantTable.restaurant_id == restaurant_id,
                RestaurantTable.active.is_(True),
            )
        )
    ).scalar_one()
    open_sittings = (
        await db.execute(
            select(func.count())
            .select_from(TableSitting)
            .where(
                TableSitting.restaurant_id == restaurant_id,
                TableSitting.closed_at.is_(None),
            )
        )
    ).scalar_one()
    return tables, open_sittings


def _setting_note() -> str:
    """The deployment-wide gate, said once at the top of `status`.

    ⚠️ `ordering_pilot_restaurant_ids` IS REPORTED EVEN WHEN EMPTY, because
    `app/core/config.py` warns in capitals that "EMPTY MEANS EVERY RESTAURANT,
    NOT NONE" — a reader who assumes the opposite is the failure this line is
    here to prevent.
    """
    if not settings.ordering_table_flow_enabled:
        return (
            "ordering_table_flow_enabled is FALSE for this deployment — no table "
            "scan reaches the Flow\n  anywhere, whatever the column below says."
        )
    pilots = settings.ordering_pilot_restaurant_ids
    where = (
        f"restaurants {sorted(pilots)}" if pilots else "EVERY restaurant (the list is empty)"
    )
    published = "published" if settings.ordering_table_flow_published else "DRAFT mode"
    return f"ordering_table_flow_enabled is true for {where}, sending in {published}."


async def status(db) -> int:
    """Every restaurant's dine-in readiness. Changes nothing."""
    print(_setting_note())
    print()

    rows = (
        await db.execute(select(Restaurant).order_by(Restaurant.id))
    ).scalars().all()
    if not rows:
        print("No restaurants.")
        return 0

    for r in rows:
        tables, open_sittings = await _counts(db, r.id)
        state = "on " if r.dine_in_enabled else "off"

        # Only the blockers that apply. A restaurant with dine-in off is not
        # missing a phone number — it is simply not doing dine-in, and listing
        # three faults against it would bury the one row that matters.
        gaps = []
        if r.dine_in_enabled:
            if not r.whatsapp_phone:
                gaps.append("no whatsapp_phone, so a table QR points nowhere")
            if not tables:
                gaps.append("no active tables to scan")
        note = f"  ⚠️ {'; '.join(gaps)}" if gaps else ""
        sitting = f"  {open_sittings} open" if open_sittings else ""

        print(
            f"  {r.id:>4}  {r.name[:36]:<36} dine-in {state}  "
            f"{tables} table(s){sitting}{note}"
        )
    return 0


async def set_state(db, restaurant_id: int, value: str) -> int:
    if value not in STATES:
        print(
            f"refused: {value!r} is not a state. One of: "
            f"{', '.join(sorted(STATES))}",
            file=sys.stderr,
        )
        return 1
    wanted = STATES[value]

    restaurant = await db.get(Restaurant, restaurant_id)
    if restaurant is None:
        print(f"refused: no restaurant {restaurant_id}", file=sys.stderr)
        return 1

    before = restaurant.dine_in_enabled
    if before is wanted:
        print(
            f"{restaurant.name} already has dine-in {value}. Nothing to do."
        )
        # Still report the gaps: "already on" is the most likely thing to be
        # typed by someone wondering why dine-in is not working.
        return await _report(db, restaurant, wanted)

    restaurant.dine_in_enabled = wanted
    await db.commit()
    print(
        f"{restaurant.name}: dine-in "
        f"{'on' if before else 'off'} -> {'on' if wanted else 'off'}"
    )
    return await _report(db, restaurant, wanted)


async def _report(db, restaurant: Restaurant, enabled: bool) -> int:
    """What the write does and does not accomplish, said out loud."""
    tables, open_sittings = await _counts(db, restaurant.id)

    if not enabled:
        # ⚠️ AN OPEN SITTING IS LEFT ALONE, DELIBERATELY. §190 settled this:
        # turning the capability off "should not strand a paid round — let an
        # open sitting run to its close". Diners mid-meal keep their cart and
        # their rounds; it is the next SCAN that stops working.
        if open_sittings:
            print(
                f"  {open_sittings} sitting(s) still open — they run to their "
                "close as normal.\n"
                "  No new scan will open another."
            )
        else:
            print("  No new table scan will open a sitting here.")
        return 0

    if not settings.ordering_table_flow_enabled:
        print(
            "  ⚠️ AND IT WILL STILL NOT WORK: ordering_table_flow_enabled is "
            "false for this\n"
            "     deployment, so `table_flow.enabled()` refuses before the "
            "column is read.\n"
            "     A scan falls back to the ordinary greeting (§190's chat path)."
        )
    if not restaurant.whatsapp_phone:
        print(
            "  ⚠️ No whatsapp_phone: a table QR has no chat to open. Set it "
            "before printing codes."
        )
    if not tables:
        print(
            "  ⚠️ No active tables. Add one in the console, then print its code."
        )
    if settings.ordering_table_flow_enabled and restaurant.whatsapp_phone and tables:
        mode = (
            "every diner"
            if settings.ordering_table_flow_published
            else "WhatsApp numbers holding a role on the Meta app (DRAFT, §44)"
        )
        print(f"  A scan of one of its {tables} table(s) now opens the Flow for {mode}.")
    return 0


async def main(argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(__doc__)
        return 0

    async with SessionLocal() as db:
        if argv[0] == "status":
            return await status(db)
        # ⚠️ ONE RESTAURANT, AND THE ID IS REQUIRED. `repair.yml`'s `fulfilment`
        # task states the reason for its own refusal of a blank: a loop over
        # every tenant would turn a feature on for kitchens that never agreed to
        # it. Dine-in charges a fee and changes what a diner is sent; same rule.
        if argv[0] == "set" and len(argv) == 3 and argv[1].isdigit():
            return await set_state(db, int(argv[1]), argv[2])

    print(__doc__, file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main(sys.argv[1:])))
