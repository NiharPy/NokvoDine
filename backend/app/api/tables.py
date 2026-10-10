"""`/api/tables` — the tables a diner can sit at, and the codes printed on them.

README §189. An owner names a table; this mints its code
(`app/dine_in/codes.py`), hands back the `wa.me` link that code belongs in, and
renders the QR a diner scans.

Tenant-scoped through `app/core/tenancy.py`, never from a body or a query
parameter — the rule `app/api/whatsapp.py` states and
`tests/api/test_route_authz.py` enforces on the assembled app.

⚠️ **THE CODE IS NOT SETTABLE, AND NEITHER IS THE LINK.** `TableCreate` carries
a label and nothing else. A restaurant choosing its own code could collide with
another of its tables, pick a shape `codes.find` cannot recognise, or — with an
`ND` prefix — have every scan of it swallowed by the order-code lookup in
`app/api/webhooks.py` before dine-in saw it.

⚠️ **CHANGING THE RESTAURANT'S WHATSAPP NUMBER INVALIDATES EVERY PRINTED
STICKER.** The code is stable, but the link a QR encodes points at
`restaurants.whatsapp_phone`, so a number change silently sends every scan to
the old line. Nothing here can prevent that; what it can do is not cache the
image, so a reprint after a number change is correct. Worth a word in the
console beside the number, not only here.
"""

from __future__ import annotations

import io
import logging
from typing import Annotated
from urllib.parse import quote

import qrcode
from fastapi import APIRouter, Depends, HTTPException, Response, status
from qrcode.image.svg import SvgPathImage
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.auth import CurrentUser
from app.core.db import get_session
from app.core.tenancy import RestaurantId
from app.dine_in import sittings
from app.models.order import Order
from app.dine_in.codes import unique_code
from app.models.restaurant import Restaurant
from app.models.table import RestaurantTable, TableSitting, TableSittingMember
from app.schemas.table import (
    BillOut,
    ResentOut,
    TableCreate,
    TableMoney,
    TableOut,
    TableUpdate,
)

log = logging.getLogger("nokvo.api.tables")
router = APIRouter(prefix="/api/tables", tags=["tables"])
SessionDep = Annotated[AsyncSession, Depends(get_session)]


def prefilled_text(code: str) -> str:
    """The message a scan drops into the diner's compose box.

    ⚠️ **THE TABLE'S LABEL IS DELIBERATELY NOT IN IT.** Owners name tables both
    "7" and "Table 7", so any sentence wrapping the label reads wrong for half
    of them ("I'm at 7", "I'm at Table Table 7"). The code identifies the table
    and the bot's reply names it back — a confirmation from the system is worth
    more to a diner than an echo of their own message anyway.

    ⚠️ **AND THE CODE IS LAST, WHERE AN EDIT IS LEAST LIKELY TO LAND.** WhatsApp
    lets a diner type before sending, and what they type goes at the end of
    nothing — the cursor sits after the text. `codes.find` scans rather than
    matches precisely because this message is editable, but putting the code
    where a greeting is least likely to displace it costs nothing.
    """
    return f"Hi! I'd like to order — {code}"


def wa_link(restaurant: Restaurant, table: RestaurantTable) -> str | None:
    """The `wa.me` link this table's QR encodes, or None with no number.

    Same shape as `app/api/orders.py:_wa_link`. None rather than a raise: the
    list has to render for a restaurant that has not connected WhatsApp yet,
    and the card is where that gap gets explained.
    """
    phone = (restaurant.whatsapp_phone or "").strip()
    if not phone:
        return None
    return f"https://wa.me/{phone}?text={quote(prefilled_text(table.code))}"


async def _restaurant(db: AsyncSession, rid: int) -> Restaurant:
    restaurant = await db.get(Restaurant, rid)
    if restaurant is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "restaurant not found")
    return restaurant


async def _owned(db: AsyncSession, table_id: int, rid: int) -> RestaurantTable:
    """Fetch a table, or 404 if it does not exist *or* is not this tenant's.

    Same response either way, deliberately — a distinct 403 would confirm that
    an id exists in somebody else's restaurant. The rule `app/api/menu.py`
    states for its own rows.
    """
    table = await db.get(RestaurantTable, table_id)
    if table is None or table.restaurant_id != rid:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "table not found")
    return table


def _money(sitting: TableSitting | None, owed_paise: int) -> TableMoney | None:
    """This table's money, or None when nobody is sitting at it.

    ⚠️ **NONE RATHER THAN ZEROES ON A FREE TABLE.** `paid: false` and
    `owed: 0` are both true of a table with nobody at it and they read as a
    statement about a visit — which is how a console comes to show "unpaid"
    beside an empty table. The absence is the honest answer.
    """
    if sitting is None:
        return None
    return TableMoney(
        owed_paise=owed_paise,
        billed_paise=sitting.settled_paise,
        # ⚠️ KEYED ON `settled_at`, NOT ON `settlement_txnid`. The txnid is set
        # when the BILL goes out; only a verified capture writes the timestamp.
        # Reading the id as "paid" would mark every table paid the moment staff
        # pressed Settle — see `app/dine_in/settle.py:apply_payment`.
        paid=sitting.settled_at is not None,
    )


def _out(
    table: RestaurantTable,
    restaurant: Restaurant,
    sitting: TableSitting | None = None,
    seated: int = 0,
    owed_paise: int = 0,
) -> TableOut:
    return TableOut(
        id=table.id,
        label=table.label,
        code=table.code,
        active=table.active,
        created_at=table.created_at,
        wa_link=wa_link(restaurant, table),
        open_sitting_id=sitting.id if sitting is not None else None,
        seated=seated,
        opened_at=sitting.opened_at if sitting is not None else None,
        money=_money(sitting, owed_paise),
    )


async def _occupancy(
    db: AsyncSession, rid: int
) -> dict[int, tuple[TableSitting, int, int]]:
    """`{table_id: (open sitting, how many are seated, what it owes)}`.

    ⚠️ **TWO QUERIES FOR THE WHOLE FLOOR, NOT TWO PER TABLE.** A restaurant with
    forty tables would otherwise make the console page eighty round trips to
    render a badge — the same argument `list_orders` makes for building the
    board from one query.
    """
    open_sittings = (
        (
            await db.execute(
                select(TableSitting).where(
                    TableSitting.restaurant_id == rid,
                    TableSitting.closed_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    if not open_sittings:
        return {}

    counts = dict(
        (
            await db.execute(
                select(
                    TableSittingMember.sitting_id, func.count(TableSittingMember.id)
                )
                .where(
                    TableSittingMember.sitting_id.in_(
                        [s.id for s in open_sittings]
                    )
                )
                .group_by(TableSittingMember.sitting_id)
            )
        ).all()
    )
    # ⚠️ **THE MONEY IN ONE MORE QUERY, NOT ONE PER TABLE (§210).** The rule this
    # function already states, extended rather than broken: a forty-table floor
    # must not cost forty `sittings.tab` calls to render a badge. So the owed
    # total is summed across every open sitting at once and handed back beside
    # the occupancy.
    #
    # ⚠️ **AND IT MIRRORS `sittings.tab`'S PREDICATE RATHER THAN CALLING IT.**
    # `tab` answers for ONE sitting and returns the rounds as well, which this
    # does not need; what must not drift is the WHERE — `OWED` and
    # `paid_at IS NULL`, the pair that tells a served round from a pre-§205
    # uncooked one. Both read the same constant.
    owed = dict(
        (
            await db.execute(
                select(Order.table_sitting_id, func.sum(Order.total_paise))
                .where(
                    Order.table_sitting_id.in_([s.id for s in open_sittings]),
                    Order.status.in_(sittings.OWED),
                    Order.paid_at.is_(None),
                )
                .group_by(Order.table_sitting_id)
            )
        ).all()
    )
    return {
        s.table_id: (s, counts.get(s.id, 0), int(owed.get(s.id) or 0))
        for s in open_sittings
    }


@router.get("", response_model=list[TableOut])
async def list_tables(db: SessionDep, rid: RestaurantId) -> list[TableOut]:
    """Every table, oldest first — the order an owner added them in.

    Not sorted by label: "10" sorts before "2" as a string, and parsing a label
    into a number would be inventing a schema the owner did not agree to. The
    console can sort what it likes; the API answers in a stable order.
    """
    restaurant = await _restaurant(db, rid)
    tables = (
        (
            await db.execute(
                select(RestaurantTable)
                .where(RestaurantTable.restaurant_id == rid)
                .order_by(RestaurantTable.id)
            )
        )
        .scalars()
        .all()
    )
    busy = await _occupancy(db, rid)
    return [
        _out(table, restaurant, *busy.get(table.id, (None, 0, 0)))
        for table in tables
    ]


@router.post("", response_model=TableOut, status_code=status.HTTP_201_CREATED)
async def create_table(
    body: TableCreate, db: SessionDep, rid: RestaurantId
) -> TableOut:
    """Add a table. The label is the owner's; the code is ours.

    ⚠️ **A DUPLICATE LABEL IS A 409, NOT A SECOND TABLE.** Two tables called "7"
    give the kitchen a ticket nobody can deliver — see
    `uq_table_restaurant_label`. The constraint is what decides, not a check
    before the insert: two staff adding "7" at once would both pass a check.
    """
    restaurant = await _restaurant(db, rid)
    table = RestaurantTable(
        restaurant_id=rid,
        label=body.label,
        code=await unique_code(db, rid),
    )
    db.add(table)
    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"You already have a table called {body.label}.",
        ) from None
    await db.refresh(table)
    log.info("restaurant %s added table %s (%s)", rid, table.label, table.code)
    return _out(table, restaurant)


@router.patch("/{table_id}", response_model=TableOut)
async def update_table(
    table_id: int, body: TableUpdate, db: SessionDep, rid: RestaurantId
) -> TableOut:
    """Rename a table, or take it out of service.

    ⚠️ **THE CODE SURVIVES BOTH.** A renamed table keeps its code, because the
    sticker on it is already printed — regenerating one on a rename would mean
    every rename is a reprint, and an owner fixing a typo does not expect to
    walk the floor afterwards.
    """
    restaurant = await _restaurant(db, rid)
    table = await _owned(db, table_id, rid)

    if body.label is not None:
        table.label = body.label
    if body.active is not None:
        table.active = body.active

    try:
        await db.commit()
    except IntegrityError:
        await db.rollback()
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            f"You already have a table called {body.label}.",
        ) from None
    await db.refresh(table)
    return _out(table, restaurant)


@router.delete("/{table_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_table(table_id: int, db: SessionDep, rid: RestaurantId) -> None:
    """Remove a table.

    ⚠️ **DEACTIVATING IS USUALLY WHAT AN OWNER MEANS**, and the console offers
    that first: a table out for repair should stop taking scans without
    disappearing. Deletion stays available for a table that was added by
    mistake.
    """
    await db.delete(await _owned(db, table_id, rid))
    await db.commit()


@router.get("/{table_id}/qr.svg")
async def table_qr(table_id: int, db: SessionDep, rid: RestaurantId) -> Response:
    """The QR a diner scans, as SVG.

    ⚠️ **SVG RATHER THAN PNG, BECAUSE THIS GETS PRINTED.** A raster code pinned
    to a laminated card is the one image in this product whose resolution is
    chosen by a printer rather than a screen, and `qrcode`'s SVG factory needs
    no Pillow and no size guess. Rendered server-side with the `qrcode==8.2`
    already in `requirements.txt` — the frontend gains no dependency, and
    `app/core/mfa.py:qr_ascii` proves the library is already carried.

    ⚠️ **ERROR CORRECTION `M`, NOT `L`.** This code lives on a restaurant table.
    It will be splashed, scuffed and partly covered by a napkin, and `M`
    recovers about 15% of a damaged symbol for a few more modules of size.

    ⚠️ **AND IT IS NOT CACHED.** The code is stable but the link is not: it
    points at `restaurants.whatsapp_phone`, so a number change must produce a
    different image the next time somebody prints one.
    """
    restaurant = await _restaurant(db, rid)
    table = await _owned(db, table_id, rid)

    link = wa_link(restaurant, table)
    if link is None:
        # 409, the code `app/core/tenancy.py` uses for "this account is not
        # ready for what you asked" — there is nothing wrong with the request.
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "Connect your restaurant's WhatsApp number before printing codes.",
        )

    code = qrcode.QRCode(
        error_correction=qrcode.constants.ERROR_CORRECT_M, border=2
    )
    code.add_data(link)
    buffer = io.BytesIO()
    code.make_image(image_factory=SvgPathImage).save(buffer)

    return Response(
        content=buffer.getvalue(),
        media_type="image/svg+xml",
        headers={"cache-control": "private, no-store"},
    )


@router.post("/{table_id}/close", response_model=TableOut)
async def close_table(
    table_id: int, db: SessionDep, rid: RestaurantId, actor: CurrentUser
) -> TableOut:
    """The group has left. Close the sitting and free the table (§190).

    ⚠️ **THIS IS THE ONLY WAY A SITTING ENDS, AND IT IS DELIBERATELY A PERSON'S
    DECISION.** Nothing infers that a table has emptied: a group that has paid
    for their mains may still order dessert, so an automatic close on payment
    would split one meal into two bills and a timeout would end a slow one. The
    staff can see the table.

    ⚠️ **AND IT CANCELS WHATEVER NOBODY PAID FOR.** `place_order` reserves
    portions at placement, so a round left unpaid holds stock until the SLA
    sweeper expires it an hour later — on a dish with four portions left that is
    stock withheld from the next table for diners who have gone home. See
    `app/dine_in/sittings.py:close`.

    Idempotent: a table with no open sitting is simply a free table, which is
    what two staff tapping this at once both want to be told.
    """
    restaurant = await _restaurant(db, rid)
    table = await _owned(db, table_id, rid)

    sitting = await db.scalar(
        select(TableSitting).where(
            TableSitting.table_id == table.id, TableSitting.closed_at.is_(None)
        )
    )
    if sitting is not None:
        cancelled = await sittings.close(
            db, sitting, restaurant, by_user_id=actor.id
        )
        log.info(
            "user %s closed table %s (%s unpaid rounds cancelled)",
            actor.id, table.label, cancelled,
        )

    return _out(table, restaurant)


@router.post("/{table_id}/redo", response_model=ResentOut)
async def redo_table(
    table_id: int, db: SessionDep, rid: RestaurantId, actor: CurrentUser
) -> ResentOut:
    """Send this table its menu Flow again (README §209).

    The form goes out when somebody scans the sticker, and §191 offers it again
    after a round is placed — "which is what a round is". What had no answer was
    the table that lost it another way: a diner who closed it and scrolled past,
    a phone that scanned before anybody sat down, a group wanting dessert an hour
    later without digging for an old message.

    ⚠️ **IT RE-OFFERS THE MENU AND DOES NOT TOUCH THE CART.** A "redo" that
    emptied the table's order would throw away a round somebody is part-way
    through, which is not what the word means to whoever pressed it.

    ⚠️ **NOT AUDITED, UNLIKE SETTLE AND THE HOURS.** Those change money or
    whether a diner can order; this re-sends a message. The audit log is read
    during incidents and a row per button press would be noise in it — the send
    itself is in the log, with its counts.
    """
    from app.dine_in import resend

    restaurant = await _restaurant(db, rid)
    table = await _owned(db, table_id, rid)

    try:
        outcome = await resend.to_table(db, restaurant, table)
    except resend.NobodySeated as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None

    log.info(
        "user %s re-sent the dine-in menu for table %s (%s sent)",
        actor.id, table.label, outcome.sent,
    )
    return ResentOut(
        sent=outcome.sent,
        outside_window=outcome.outside_window,
        paused=outcome.paused,
        failed=outcome.failed,
    )


@router.post("/{table_id}/settle", response_model=BillOut)
async def settle_table(
    table_id: int, db: SessionDep, rid: RestaurantId, actor: CurrentUser
) -> BillOut:
    """Bill this table for its whole visit (README §205).

    ⚠️ **THIS IS THE ONLY WAY A TABLE PAYS, AND IT IS DELIBERATELY A PERSON'S
    DECISION — THE SAME ARGUMENT `close` MAKES ABOUT ENDING ONE.** Nothing
    infers that a group has finished eating: a table that has had its mains may
    well order dessert, and a bill sent on a timer or on the last round being
    served would split one meal into two. Staff can see the table.

    ⚠️ **IT DOES NOT CLOSE THE TABLE.** Settling is about money and closing is
    about furniture; §190's rule is that an automatic close on payment would end
    a meal that is not over. `close` refuses until this has happened, which is
    the only ordering between the two that the system enforces.

    ⚠️ **AND THE LINK IS NOT IN THE RESPONSE.** It goes to the diners over
    WhatsApp. A payment link on a console screen is one a staff member can tap,
    and a table's bill paid from behind the counter is a card payment nobody at
    the table authorised.
    """
    from app.dine_in import settle as settlement

    restaurant = await _restaurant(db, rid)
    table = await _owned(db, table_id, rid)

    sitting = await db.scalar(
        select(TableSitting).where(
            TableSitting.table_id == table.id, TableSitting.closed_at.is_(None)
        )
    )
    if sitting is None:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Nobody is sitting at this table."
        )

    try:
        bill = await settlement.settle(
            db, sitting, restaurant, by_user_id=actor.id
        )
    except settlement.AlreadySettled as exc:
        # 409 rather than 200: two staff tapping Settle must not both believe
        # they sent a bill, because the second would go looking for why the
        # diner got two links.
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None
    except settlement.NothingToSettle as exc:
        raise HTTPException(status.HTTP_409_CONFLICT, str(exc)) from None

    log.info(
        "user %s billed table %s — %s across %s round(s)",
        actor.id, table.label, bill.total_paise, len(bill.rounds),
    )
    return BillOut(
        sitting_id=bill.sitting_id,
        total_paise=bill.total_paise,
        rounds=[r.code for r in bill.rounds],
        told=len(bill.members),
    )
