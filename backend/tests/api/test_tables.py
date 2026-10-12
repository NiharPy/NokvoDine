"""`/api/tables` — the tables an owner adds, and the codes printed on them.

README §189. The code is minted, never accepted from a request, and
`test_a_restaurant_cannot_choose_its_own_code` is the one that matters: a
restaurant picking its own could collide with another of its tables, pick a
shape `codes.find` cannot recognise, or — with an `ND` prefix — have every scan
of it swallowed by the order-code lookup in `app/api/webhooks.py`.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.dine_in import codes
from app.models import Restaurant, UserRole
from app.models.table import RestaurantTable


@pytest.fixture
async def owner(client, restaurant, make_user, sign_in):
    sign_in(client, await make_user("owner", role=UserRole.owner, restaurant=restaurant))
    return restaurant


@pytest.fixture
async def connected(db, owner):
    """A restaurant whose WhatsApp number is set, so a QR has a destination."""
    owner.whatsapp_phone = "917816002797"
    await db.commit()
    return owner


# ------------------------------------------------------------------- the CRUD


async def test_a_new_restaurant_has_no_tables(client, owner):
    assert (await client.get("/api/tables")).json() == []


async def test_adding_a_table_mints_a_code(client, owner):
    created = await client.post("/api/tables", json={"label": "7"})

    assert created.status_code == 201
    body = created.json()
    assert body["label"] == "7"
    assert body["active"] is True
    # ⚠️ THE SHAPE, NOT JUST THE PRESENCE. A code the scanner cannot recognise
    # is a sticker nobody can use, and `codes.PATTERN` is the only definition
    # of what recognisable means.
    assert codes.PATTERN.fullmatch(body["code"]), body["code"]


async def test_the_label_is_tidied_before_it_is_stored(client, owner):
    """"Table  7" and "Table 7" must not both exist — they read as the same
    table to every human and differ only to the unique constraint."""
    first = await client.post("/api/tables", json={"label": "Table  7"})
    assert first.json()["label"] == "Table 7"

    clash = await client.post("/api/tables", json={"label": "Table 7"})
    assert clash.status_code == 409


async def test_two_tables_cannot_share_a_label(client, owner):
    """⚠️ A KITCHEN WITH TWO TABLE 7s HAS A TICKET NOBODY CAN DELIVER. The
    refusal names the label, because "409" alone does not tell an owner which
    of the names they typed was already taken."""
    assert (await client.post("/api/tables", json={"label": "7"})).status_code == 201

    clash = await client.post("/api/tables", json={"label": "7"})
    assert clash.status_code == 409
    assert "7" in clash.json()["detail"]


async def test_a_blank_label_is_refused(client, owner):
    assert (await client.post("/api/tables", json={"label": "   "})).status_code == 422


async def test_tables_come_back_in_the_order_they_were_added(client, owner):
    for label in ("7", "2", "10"):
        await client.post("/api/tables", json={"label": label})

    # Not sorted by label: "10" sorts before "2" as a string, and parsing a
    # label into a number invents a schema the owner did not agree to.
    assert [t["label"] for t in (await client.get("/api/tables")).json()] == [
        "7", "2", "10",
    ]


async def test_renaming_a_table_keeps_its_code(client, owner):
    """⚠️ A RENAME MUST NOT BE A REPRINT. The sticker is already on the table;
    an owner fixing a typo does not expect to walk the floor afterwards."""
    table = (await client.post("/api/tables", json={"label": "7"})).json()

    renamed = await client.patch(
        f"/api/tables/{table['id']}", json={"label": "Window 7"}
    )

    assert renamed.json()["label"] == "Window 7"
    assert renamed.json()["code"] == table["code"]


async def test_a_table_can_be_taken_out_of_service(client, owner):
    """Deactivating rather than deleting is what an owner means for a table
    that is out for repair — the orders that reference it survive."""
    table = (await client.post("/api/tables", json={"label": "7"})).json()

    off = await client.patch(f"/api/tables/{table['id']}", json={"active": False})

    assert off.json()["active"] is False
    assert off.json()["label"] == "7", "a PATCH of one field must not blank the other"


async def test_a_table_can_be_deleted(client, db, owner):
    table = (await client.post("/api/tables", json={"label": "7"})).json()

    assert (await client.delete(f"/api/tables/{table['id']}")).status_code == 204
    assert (await client.get("/api/tables")).json() == []


# ----------------------------------------------------------------- the code


async def test_a_restaurant_cannot_choose_its_own_code(client, db, owner):
    """⚠️ A KITCHEN MUST NOT BE ABLE TO PRICE ITS OWN TABLE CODE.

    Pydantic ignores unknown keys, so this does not 422 — the field is accepted
    and discarded, which is the behaviour worth pinning. An `ND` prefix is the
    specific danger: it would be read as an order code by
    `app/api/webhooks.py`, and every scan of that table answered with "no such
    order".
    """
    created = await client.post(
        "/api/tables", json={"label": "7", "code": "NDTABLE1"}
    )

    assert created.json()["code"] != "NDTABLE1"
    assert codes.PATTERN.fullmatch(created.json()["code"])


async def test_every_table_gets_a_different_code(client, owner):
    for label in ("1", "2", "3", "4", "5"):
        await client.post("/api/tables", json={"label": label})

    minted = [t["code"] for t in (await client.get("/api/tables")).json()]
    assert len(set(minted)) == len(minted)


# ------------------------------------------------------------------ the link


async def test_the_link_carries_the_code_and_the_restaurants_number(
    client, connected
):
    table = (await client.post("/api/tables", json={"label": "7"})).json()

    assert table["wa_link"].startswith("https://wa.me/917816002797?text=")
    # The code survives URL encoding, which is the only part of the prefilled
    # text that has to.
    assert table["code"] in table["wa_link"]


async def test_a_restaurant_with_no_whatsapp_number_gets_no_link(client, owner):
    """⚠️ **NULL, NOT A LINK TO NOWHERE.** `restaurants.whatsapp_phone` is
    nullable — "existing restaurants have none and must keep working" — and a
    QR built without it opens a chat with nobody. A sticker is laminated and
    put on furniture, so a wrong one is expensive to withdraw."""
    table = (await client.post("/api/tables", json={"label": "7"})).json()

    assert table["wa_link"] is None


# -------------------------------------------------------------------- the QR


async def test_the_qr_renders_as_svg(client, connected):
    table = (await client.post("/api/tables", json={"label": "7"})).json()

    image = await client.get(f"/api/tables/{table['id']}/qr.svg")

    assert image.status_code == 200
    assert image.headers["content-type"].startswith("image/svg+xml")
    assert b"<svg" in image.content
    # ⚠️ NOT CACHED: the code is stable but the link points at the restaurant's
    # number, so a number change must produce a different image on the next
    # print.
    assert "no-store" in image.headers["cache-control"]


async def test_the_qr_is_refused_before_a_number_is_connected(client, owner):
    """A 409, the code `app/core/tenancy.py` uses for "this account is not
    ready for what you asked" — there is nothing wrong with the request, and
    the message says what to do about it."""
    table = (await client.post("/api/tables", json={"label": "7"})).json()

    refused = await client.get(f"/api/tables/{table['id']}/qr.svg")

    assert refused.status_code == 409
    assert "WhatsApp" in refused.json()["detail"]


# -------------------------------------------------------- occupancy and closing


@pytest.fixture
async def seated(db, client, owner):
    """A table with somebody sitting at it."""
    from app.dine_in import sittings
    from app.models.table import RestaurantTable as T

    owner.dine_in_enabled = True
    await db.commit()
    created = (await client.post("/api/tables", json={"label": "7"})).json()
    row = await db.get(T, created["id"])
    await sittings.open_at(db, row, "919000000077", display_name="Nihar")
    await sittings.open_at(db, row, "919000000088")
    return created


async def test_a_free_table_reports_nobody(client, owner):
    table = (await client.post("/api/tables", json={"label": "7"})).json()

    assert table["open_sitting_id"] is None
    assert table["seated"] == 0
    assert table["opened_at"] is None


async def test_an_occupied_table_says_how_many_are_at_it(client, seated):
    """⚠️ A COUNT, NOT THE NUMBERS. "3 seated" is what a floor manager wants;
    a list of phone numbers is not, and publishing one to a console page would
    be handing out diners' contact details to anybody with a staff login."""
    listed = (await client.get("/api/tables")).json()[0]

    assert listed["open_sitting_id"] is not None
    assert listed["seated"] == 2
    assert listed["opened_at"] is not None


async def test_closing_a_table_frees_it(client, db, seated):
    closed = await client.post(f"/api/tables/{seated['id']}/close")

    assert closed.status_code == 200
    assert closed.json()["open_sitting_id"] is None
    assert closed.json()["seated"] == 0
    # And the table itself is untouched — the code on the sticker still works
    # for the next group.
    assert closed.json()["code"] == seated["code"]


async def test_closing_a_free_table_is_fine(client, owner):
    """Two staff will tap it, and a table with nobody at it is simply a free
    table — which is what both of them want to be told."""
    table = (await client.post("/api/tables", json={"label": "7"})).json()

    first = await client.post(f"/api/tables/{table['id']}/close")
    second = await client.post(f"/api/tables/{table['id']}/close")

    assert (first.status_code, second.status_code) == (200, 200)


async def test_another_tenant_cannot_close_this_table(
    client, db, seated, make_user, sign_in
):
    other = Restaurant(slug="other", name="Other Kitchen", owner_phone="919000000002")
    db.add(other)
    await db.commit()
    await db.refresh(other)
    sign_in(client, await make_user("intruder", role=UserRole.owner, restaurant=other))

    refused = await client.post(f"/api/tables/{seated['id']}/close")

    assert refused.status_code == 404


# ----------------------------------------------------------------- tenancy


async def test_another_tenant_cannot_see_or_touch_these_tables(
    client, db, owner, make_user, sign_in
):
    """Scoped from the session, never from a body — the rule
    `tests/api/test_route_authz.py` enforces on the assembled app. The intruder
    gets a 404 rather than a 403, because a 403 would confirm the id exists in
    somebody else's restaurant."""
    mine = (await client.post("/api/tables", json={"label": "7"})).json()

    other = Restaurant(slug="other", name="Other Kitchen", owner_phone="919000000002")
    db.add(other)
    await db.commit()
    await db.refresh(other)
    sign_in(client, await make_user("intruder", role=UserRole.owner, restaurant=other))

    assert (await client.get("/api/tables")).json() == []
    assert (await client.get(f"/api/tables/{mine['id']}/qr.svg")).status_code == 404
    assert (
        await client.patch(f"/api/tables/{mine['id']}", json={"label": "stolen"})
    ).status_code == 404
    assert (await client.delete(f"/api/tables/{mine['id']}")).status_code == 404

    # And the victim's table is untouched.
    survivor = (
        await db.execute(
            select(RestaurantTable).where(RestaurantTable.id == mine["id"])
        )
    ).scalar_one()
    assert survivor.label == "7"


async def test_two_restaurants_may_hold_the_same_label(client, db, owner, make_user, sign_in):
    """Uniqueness is per restaurant, never global. Every restaurant has a
    table 7, and the tenant is resolved from the number a scan arrives on
    rather than from anything in the code."""
    await client.post("/api/tables", json={"label": "7"})

    other = Restaurant(slug="other", name="Other Kitchen", owner_phone="919000000002")
    db.add(other)
    await db.commit()
    await db.refresh(other)
    sign_in(client, await make_user("second", role=UserRole.owner, restaurant=other))

    assert (await client.post("/api/tables", json={"label": "7"})).status_code == 201


# ------------------------------------------------- what a table owes (§210)
#
# A table has three money states and staff act differently in each: food
# ordered and not billed (settle it), a bill sent and unpaid (wait), a bill
# paid (clear the table). A card showing one amount with no state is one that
# reads "₹1,280" to somebody who cannot tell whether to chase it.


async def _occupied(db, restaurant, diner="919000000001"):
    from app.models.table import RestaurantTable, TableSitting, TableSittingMember

    table = RestaurantTable(
        restaurant_id=restaurant.id, label="7", code="TBLK7M2P"
    )
    db.add(table)
    await db.commit()
    await db.refresh(table)
    sitting = TableSitting(restaurant_id=restaurant.id, table_id=table.id)
    db.add(sitting)
    await db.commit()
    await db.refresh(sitting)
    db.add(
        TableSittingMember(
            sitting_id=sitting.id, restaurant_id=restaurant.id, diner_wa_id=diner
        )
    )
    await db.commit()
    return table, sitting


async def test_a_free_table_reports_no_money_at_all(client, owner, db):
    """⚠️ **NONE RATHER THAN ZEROES.** `paid: false` and `owed: 0` are both true
    of a table nobody is sitting at, and they read as a statement about a visit
    — which is how a console comes to show "unpaid" beside an empty table."""
    from app.models.table import RestaurantTable

    db.add(RestaurantTable(restaurant_id=owner.id, label="9", code="TBLZ9P4Q"))
    await db.commit()

    rows = (await client.get("/api/tables")).json()

    assert [row["money"] for row in rows] == [None]


async def _dish(db, restaurant, price_paise=32000):
    """One orderable dish. `tests/api` has no `menu` fixture — the cart suite's
    lives in `tests/cart/conftest.py`, and importing it here would drag a whole
    menu in to place one round."""
    from app.models.menu import MenuCategory, MenuItem

    category = MenuCategory(
        restaurant_id=restaurant.id, slug="mains", title="Mains"
    )
    db.add(category)
    await db.commit()
    await db.refresh(category)
    item = MenuItem(
        category_id=category.id,
        restaurant_id=restaurant.id,
        slug="biryani",
        name="Chicken Biryani",
        price_paise=price_paise,
        available=True,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return item


async def test_an_occupied_table_shows_what_it_owes(
    client, owner, db, monkeypatch
):
    from app.cart.service import CartService
    from app.core.config import settings
    from app.orders import payments as pay
    from app.orders.service import OrderService

    monkeypatch.setattr(pay, "enabled", lambda restaurant: True)
    # §230: the tab is a per-restaurant column now. The kitchen here is
    # `owner`, and the column already defaults ON — stated anyway, because this
    # test is about what a table OWES and that only exists on a tab.
    owner.dine_in_running_tab = True

    table, _ = await _occupied(db, owner)
    dish = await _dish(db, owner)
    await CartService(db).add_item(owner.id, "919000000001", dish.id, 2)
    placed = await OrderService(db).place_order(owner.id, "919000000001")

    row = next(
        r for r in (await client.get("/api/tables")).json() if r["id"] == table.id
    )

    assert row["money"]["owed_paise"] == placed.total_paise
    assert row["money"]["billed_paise"] is None, "nobody has asked for it yet"
    assert row["money"]["paid"] is False


async def test_a_billed_table_is_not_a_paid_one(client, owner, db):
    """⚠️ **KEYED ON `settled_at`, NOT ON `settlement_txnid`.** The txnid is set
    when the BILL goes out; only a verified capture writes the timestamp.
    Reading the id as "paid" would mark every table paid the moment staff
    pressed Settle."""
    from datetime import UTC, datetime

    table, sitting = await _occupied(db, owner)
    sitting.settlement_txnid = "tk1-2610-abcd"
    sitting.settled_paise = 128000
    await db.commit()

    row = next(
        r for r in (await client.get("/api/tables")).json() if r["id"] == table.id
    )
    assert (row["money"]["billed_paise"], row["money"]["paid"]) == (128000, False)

    sitting.settled_at = datetime.now(UTC)
    await db.commit()

    row = next(
        r for r in (await client.get("/api/tables")).json() if r["id"] == table.id
    )
    assert (row["money"]["billed_paise"], row["money"]["paid"]) == (128000, True)


async def test_the_floor_costs_a_fixed_number_of_queries(client, owner, db):
    """⚠️ **THE RULE `_occupancy` ALREADY STATES, EXTENDED RATHER THAN BROKEN.**
    "A restaurant with forty tables would otherwise make the console page eighty
    round trips to render a badge." The owed total is one grouped query across
    every open sitting, so adding tables must not add queries.
    """
    from sqlalchemy import event

    from app.models.table import RestaurantTable, TableSitting

    for n in range(6):
        table = RestaurantTable(
            restaurant_id=owner.id, label=f"T{n}", code=f"TBLAA00{n}"
        )
        db.add(table)
        await db.commit()
        await db.refresh(table)
        db.add(TableSitting(restaurant_id=owner.id, table_id=table.id))
    await db.commit()

    seen: list[str] = []

    def _count(conn, cursor, statement, params, context, executemany):
        seen.append(statement)

    engine = db.bind.sync_engine
    event.listen(engine, "before_cursor_execute", _count)
    try:
        rows = (await client.get("/api/tables")).json()
    finally:
        event.remove(engine, "before_cursor_execute", _count)

    assert len(rows) == 6
    # Tables, open sittings, member counts, owed totals, and the restaurant —
    # a handful, and crucially not one per table.
    assert len(seen) <= 8, seen
