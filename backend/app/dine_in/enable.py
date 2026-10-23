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


async def _menu(db, restaurant_id: int) -> tuple[int, int, int]:
    """(dishes the Flow would list, how many have a photo, how many a thumbnail).

    ⚠️ **THE SAME PREDICATE THE FLOW USES, OR THE NUMBER MEANS NOTHING.**
    Available dishes joined to their category, in menu order — what
    `table_flow.dishes_in` will show, section by section. Counting *all* menu
    rows including unavailable ones would report photographs on dishes no
    diner can reach, which is a reassuring number and the wrong one.

    ⚠️ **THE `MAX_DISHES` CAP IS GONE FROM HERE (§221), BECAUSE IT IS GONE FROM
    THE FLOW.** The form was one screen and refused a menu bigger than it could
    render; it is two screens now and the cap bounds one section, so there is no
    whole-menu horizon to mirror. See the query below.

    ⚠️ **AND THIS EXISTS BECAUSE "0 built, 0 still without a thumbnail" IS
    AMBIGUOUS.** `app/menu/thumbnails.py` selects dishes that have an
    `image_url` and no thumbnail, so a count of zero means *either* no dish has
    a photograph *or* every photographed dish already has one — opposite
    situations with opposite fixes, and §198's report could not tell them apart.
    A dine-in menu that renders as bare titles is the symptom of the first.
    """
    from app.models.menu import MenuCategory, MenuItem

    # ⚠️ **NO LIMIT SINCE §221, AND THE LIMIT IT DROPPED WAS THE POINT.** This
    # read `table_flow.MAX_DISHES` — a cap on the WHOLE menu, because the form
    # was one screen and refused a menu larger than it could show. The form is
    # two screens now and the cap bounds ONE SECTION, so there is no
    # whole-menu horizon left to mirror: every available dish can reach a
    # diner, and the readiness report should count every one of them.
    #
    # Counting a prefix would now UNDERSTATE the problem it exists to find — a
    # kitchen whose unphotographed dishes all sort late would report a clean
    # thumbnail count and still render as bare titles past the fortieth dish.
    listed = (
        select(MenuItem.id, MenuItem.image_url, MenuItem.image_thumb_b64)
        .join(MenuCategory, MenuCategory.id == MenuItem.category_id)
        .where(
            MenuItem.restaurant_id == restaurant_id,
            MenuItem.available.is_(True),
        )
        .order_by(MenuCategory.sort_order, MenuItem.sort_order, MenuItem.id)
    )
    rows = (await db.execute(listed)).all()
    photos = sum(1 for _, url, _ in rows if url)
    thumbs = sum(1 for _, _, thumb in rows if thumb)
    return len(rows), photos, thumbs


def _setting_note() -> str:
    """The deployment-wide gate, said once at the top of `status`.

    ⚠️ **`ordering_pilot_restaurant_ids` IS GONE FROM HERE, AND REPORTING IT WAS
    WORSE THAN NOT REPORTING IT (§223).** This line used to name the pilot list
    as dine-in's second gate, which was true of the code and is the reason the
    report could be read in full, agreed with in full, and still not explain why
    a table got the chat path: the list held `[1]`, the only tenant is 15, and
    nothing on screen connected a stale id in a shared list to "dine-in off".
    `table_flow.enabled` no longer consults it — dine-in's per-tenant gate is
    the column this very command writes — so naming it here would now describe a
    check that does not happen. Deployment switch, then the column, and the
    column is the per-restaurant answer.
    """
    # ⚠️ **SAID ON BOTH BRANCHES, BECAUSE A ROUND STILL HAPPENS WITHOUT THE
    # FLOW.** `ordering_table_flow_enabled` false sends a table scan to §190's
    # chat path, where a sitting opens and rounds are placed exactly as
    # normal — so the money question has the same answer and dropping this
    # paragraph on the early return would hide it in the one configuration
    # where someone is most likely to be reading this report.
    money = _money_note()
    if not settings.ordering_table_flow_enabled:
        return (
            "ordering_table_flow_enabled is FALSE for this deployment — no table "
            "scan reaches the Flow\n  anywhere, whatever the column below says."
            f"\n{money}"
        )
    where = "every restaurant whose dine-in column below is on"
    # ⚠️ **A FALLBACK NOW, NOT THE ANSWER (§226).** This flag used to decide
    # `mode: draft` for every tenant; a Flow belongs to a WABA and is born
    # DRAFT, so the send path reads `whatsapp_accounts.flow_status` per tenant
    # and uses this only where nothing has been observed. Said as a default so
    # nobody reads the header as a statement about a particular restaurant —
    # `flows status` prints the recorded value per account.
    published = (
        "published" if settings.ordering_table_flow_published else "DRAFT mode"
    )
    return (
        f"ordering_table_flow_enabled is true for {where}, sending in "
        f"{published} where a tenant's flow status is unrecorded.\n"
        f"{money}"
    )


def _money_note() -> str:
    """When a table is asked for money, and whether anything can ask.

    ⚠️ **TWO FACTS OF DIFFERENT KINDS, WHICH IS WHY THIS IS THREE LINES AND
    NOT ONE.** `dine_in_running_tab` is a COLUMN — a commercial term each
    kitchen answers for itself since §230 — so this names it and sends the
    reader to the rows. `diner_payments_enabled` is DEPLOYMENT configuration,
    so this states it outright. Collapsing them would repeat §223's mistake in
    whichever direction it collapsed.

    ⚠️ **AND THE PAIR IS WHAT ANSWERS "DOES DINE-IN SEND A PAYMENT LINK".** It
    has been asked twice and read out of the code both times, because the
    column alone cannot answer it: a `per round` kitchen under a false switch
    bills per round in name only — the round is born `new`, the kitchen cooks
    it, and no diner is ever asked for anything.
    """
    # ⚠️ **THE FOURTH GATE, ADDED LATE AND REPORTED AT ALL FOR §197's REASON.**
    # §205 made how a table PAYS a deployment setting and this report did not
    # grow with it — which is exactly the drift §197 wrote a test about. It
    # decides what a diner is told after every round: charged per round, the
    # round confirmation and "Order more" button §209 added are never reached.
    #
    # ⚠️ **PER RESTAURANT SINCE §230, SO IT IS NOT STATED HERE.** It was a
    # deployment-wide boolean and this paragraph stated it once at the top. It
    # is a commercial term now — a column each kitchen answers for itself — so
    # a single sentence would be the same mistake the pilot list made:
    # describing a per-tenant fact as deployment configuration. Each row says
    # which it is; this says where to look.
    tab = "per restaurant — see the `tab`/`per round` on each row below"
    paying = (
        "true" if settings.diner_payments_enabled
        else "FALSE — no round can be sent a payment link, whatever its column says"
    )
    return (
        f"  Money: {tab}.\n"
        "  A `tab` is billed ONCE, when staff settle the table "
        "(`app/dine_in/settle.py`),\n"
        "  not per round.\n"
        f"  DINER_PAYMENTS_ENABLED is {paying}."
    )


async def status(db) -> int:
    """Every restaurant's dine-in readiness. Changes nothing."""
    # Local, like `_menu`'s models: the money question is a neighbour's and
    # importing it at module scope would put `app.orders` behind every `set`.
    from app.orders import payments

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

        # ⚠️ **THE BLOCKERS ARE LISTED WHETHER OR NOT DINE-IN IS ON, AND THE
        # FIRST VERSION OF THIS GOT IT BACKWARDS.** It showed them only when the
        # column was already true, reasoning that a restaurant not doing dine-in
        # is not "missing" a phone number. True in the abstract, and wrong for
        # what this command is FOR: it is read to find out what is blocking
        # *before* the switch is thrown, and suppressing the answer until after
        # inverts exactly that.
        #
        # The original worry — that warnings against every uninterested
        # restaurant would bury the row that matters — is handled by saying it
        # differently rather than not saying it. `⚠️` is for a restaurant that is
        # ON and cannot work; a parenthetical is for one that would not work if
        # it were turned on.
        dishes, photos, thumbs = await _menu(db, r.id)

        gaps = []
        if not r.whatsapp_phone:
            gaps.append("no whatsapp_phone, so a table QR points nowhere")
        if not tables:
            gaps.append("no active tables to scan")
        if not dishes:
            gaps.append("no available dishes, so the menu screen is empty")

        # ⚠️ **A SEPARATE LIST, BECAUSE A MISSING PHOTOGRAPH BLOCKS NOTHING.** A
        # menu of bare titles orders food perfectly well — `menu_data` omits the
        # key rather than sending a broken image — so filing these under
        # "would block" would be false, and the one label this report must not
        # get wrong is the one that says whether dine-in works.
        #
        # They are reported at all because "it works but there are no pictures"
        # was raised as a bug and the answer was invisible in every report:
        # `thumbnails` prints "0 built, 0 still without a thumbnail" both when no
        # dish has a photograph and when every photographed dish already has a
        # thumbnail.
        #
        # ⚠️ **AND THE COUNT IS ALWAYS PRINTED, NOT ONLY AT THE EXTREMES.** The
        # first version of this flagged "none photographed" and "photographed but
        # no thumbnail" and said nothing in between — so one photograph on a menu
        # of twelve produced the same silent row as twelve of twelve. That is the
        # THIRD time this file reported by exception and had to be read by
        # noticing which line failed to appear (§198 for the phone, §199 for the
        # thumbnails, this for the proportion). State it.
        notes = []
        if dishes:
            notes.append(f"{photos}/{dishes} photographed")
        if dishes and not photos:
            notes.append("menu is text-only")
        if thumbs < photos:
            notes.append(
                f"{photos - thumbs} photo(s) without a thumbnail "
                "— run Repair / thumbnails"
            )
        # ⚠️ **ONLY WHERE THE COLUMN AND THE SWITCH DISAGREE.** `per round` is
        # already on the row below and a `tab` needs nothing said — it is
        # billed at settle, which the header states. This is the one
        # combination that reads as configured and sends nothing: a kitchen
        # charging per round with payments off, where every round reaches the
        # kitchen unpaid and no diner is ever asked for money.
        #
        # ⚠️ `payments.enabled` RATHER THAN THE SWITCH ALONE, because splitting
        # adds a condition this row can fail on its own — and a note that
        # cleared while the link was still not being sent would be worse than
        # no note at all.
        if not r.dine_in_running_tab and not payments.enabled(r):
            notes.append("per round but NO LINK is sent — see the header")

        if not gaps:
            note = ""
        elif r.dine_in_enabled:
            note = f"  ⚠️ {'; '.join(gaps)}"
        else:
            note = f"  (would block: {'; '.join(gaps)})"
        if notes:
            note += f"  · {'; '.join(notes)}"

        # ⚠️ **STATED, NOT IMPLIED BY ITS ABSENCE.** Reading "no warning about
        # the phone" as "the phone is set" requires the reader to know which
        # warnings this command can emit — which is how a report gets believed
        # for the wrong reason. §197 recorded working out that `whatsapp_phone`
        # was set that exact way, from a line that did not appear.
        phone = "phone set" if r.whatsapp_phone else "phone MISSING"
        # §230: how THIS kitchen charges a table. `per round` is worth a glance
        # because §205's tab and §209's round confirmation are both inert on it.
        money = "tab" if r.dine_in_running_tab else "per round"
        sitting = f"  {open_sittings} open" if open_sittings else ""

        print(
            f"  {r.id:>4}  {r.name[:36]:<36} dine-in {state}  {phone:<14}"
            f"{money:<10}{tables} table(s){sitting}{note}"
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

    ready = (
        settings.ordering_table_flow_enabled
        and bool(restaurant.whatsapp_phone)
        and bool(tables)
    )
    if ready:
        mode = (
            "every diner"
            if settings.ordering_table_flow_published
            else "WhatsApp numbers holding a role on the Meta app (DRAFT, §44)"
        )
        print(f"  A scan of one of its {tables} table(s) now opens the Flow for {mode}.")
        return 0

    # ⚠️ **WHAT IS ALREADY IN PLACE, SAID OUT LOUD, FOR THE SAME REASON `status`
    # NOW NAMES THE PHONE.** Above this line the output is three conditional
    # warnings, so a reader works out what passed by noticing which warning did
    # NOT appear — and that only works if you know the full set this command can
    # print. §197 recorded reaching a correct conclusion about `whatsapp_phone`
    # that way, which is a correct conclusion reached unreliably.
    done = []
    if settings.ordering_table_flow_enabled:
        done.append("ordering_table_flow_enabled")
    if restaurant.whatsapp_phone:
        done.append("whatsapp_phone")
    if tables:
        done.append(f"{tables} active table(s)")
    if done:
        print(f"  Already in place: {', '.join(done)}.")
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
