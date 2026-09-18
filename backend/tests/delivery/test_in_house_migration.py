"""`c81f4a27e6d3` — every restaurant onto its own rider, README §145.

Same approach as `tests/delivery/test_callback_token_migration.py` and for the
same reason: the chain cannot be replayed from base on SQLite, so this revision
runs against a database holding just the tables it touches.

⚠️ THE PROPERTIES WORTH A TEST ARE THE TWO REFUSALS, not the UPDATE. A data
migration that flips a boolean is hard to get wrong; one that decides nobody's
prepaid money matters, or that turns the dispatcher off underneath a rider who
is already carrying somebody's dinner, is the reason this revision raises
instead of assuming. Both guards are load-bearing exactly once — on the day
somebody runs this against a database that is not empty.

⚠️ AND THE SECOND GUARD HAS TO REFUSE ON THE RIGHT ROWS, WHICH IT DID NOT. It
blocked on every state in `app/models/delivery.py:LIVE`, `pending` included —
so one dispatch that no courier had ever accepted stopped this migration, and
with it the deploy, twice. The tests below now pin both directions: accepted
work refuses and changes nothing; unaccepted work is resolved and lets the
cutover through. README §147.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, text

REVISION = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "c81f4a27e6d3_in_house_delivery_only.py"
)


def _revision():
    spec = importlib.util.spec_from_file_location("_in_house_rev", REVISION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def conn():
    engine = create_engine("sqlite://")
    with engine.connect() as connection:
        connection.execute(text(
            "CREATE TABLE restaurants ("
            "  id INTEGER PRIMARY KEY, self_delivery BOOLEAN NOT NULL DEFAULT 0,"
            "  self_delivery_fee_paise INTEGER, delivery_fee_paise INTEGER)"
        ))
        connection.execute(text(
            "CREATE TABLE delivery_wallets ("
            "  id INTEGER PRIMARY KEY, restaurant_id INTEGER, balance_paise INTEGER)"
        ))
        # ⚠️ THE COLUMNS THE MIGRATION ACTUALLY TOUCHES, not the two it used to.
        # The guard now NAMES the rows it blocks on (order, courier reference)
        # and resolves the ones nobody took, so a fixture table of `(id, status)`
        # would fail on a column the real table has always had — and a fixture
        # that cannot run the statement is not testing the statement.
        connection.execute(text(
            "CREATE TABLE deliveries ("
            "  id INTEGER PRIMARY KEY, order_id INTEGER, status VARCHAR(20),"
            "  external_id VARCHAR(128), last_error VARCHAR(500),"
            "  updated_at TIMESTAMP)"
        ))
        connection.execute(text(
            "CREATE TABLE courier_accounts ("
            "  id INTEGER PRIMARY KEY, enabled BOOLEAN)"
        ))
        # ⚠️ THE GUARD JOINS `orders` NOW, because a dispatch row is only
        # evidence of a rider while its order is still live — see the revision.
        connection.execute(text(
            "CREATE TABLE orders ("
            "  id INTEGER PRIMARY KEY, code VARCHAR(16), status VARCHAR(20))"
        ))
        yield connection


def _upgrade(conn):
    context = MigrationContext.configure(conn)
    with Operations.context(context):
        _revision().upgrade()


def _restaurant(conn, rid, *, self_delivery=0, fee=None, advertised=None):
    conn.execute(
        text(
            "INSERT INTO restaurants "
            "(id, self_delivery, self_delivery_fee_paise, delivery_fee_paise) "
            "VALUES (:id, :sd, :fee, :adv)"
        ),
        {"id": rid, "sd": self_delivery, "fee": fee, "adv": advertised},
    )


# ------------------------------------------------------------- the refusals


def test_it_refuses_while_a_wallet_still_holds_money(conn):
    """⚠️ THE GUARD THAT PROTECTS SOMEBODY ELSE'S MONEY. Couriers are what the
    balance was prepaid FOR, so once they are gone it can never be spent down —
    it has to be refunded, and that is a payout a human makes, not something a
    migration decides at 3am inside a deploy."""
    _restaurant(conn, 1, advertised=3900)
    conn.execute(text(
        "INSERT INTO delivery_wallets (id, restaurant_id, balance_paise) "
        "VALUES (1, 1, 50000)"
    ))

    with pytest.raises(RuntimeError, match="spent down"):
        _upgrade(conn)


def test_a_zero_balance_is_not_an_obstacle(conn):
    """A wallet that exists and holds nothing is the normal end state, not a
    reason to stop — the guard is about money owed, not about the row."""
    _restaurant(conn, 1, advertised=3900)
    conn.execute(text(
        "INSERT INTO delivery_wallets (id, restaurant_id, balance_paise) "
        "VALUES (1, 1, 0)"
    ))

    _upgrade(conn)

    assert conn.execute(text("SELECT self_delivery FROM restaurants")).scalar() == 1


def _delivery(conn, did, status, *, order_id=None, external_id=None):
    conn.execute(
        text(
            "INSERT INTO deliveries (id, order_id, status, external_id) "
            "VALUES (:id, :order, :status, :ext)"
        ),
        {"id": did, "order": order_id, "status": status, "ext": external_id},
    )


def _order(conn, oid, status, *, code=None):
    conn.execute(
        text("INSERT INTO orders (id, code, status) VALUES (:id, :code, :status)"),
        {"id": oid, "code": code or f"ND{oid:07d}", "status": status},
    )


@pytest.mark.parametrize("status", ["booked", "assigned", "picked_up"])
def test_it_refuses_while_food_is_with_a_courier_that_accepted_it(conn, status):
    """A courier that has accepted is a rider on the way or already carrying.
    Turning the dispatcher off underneath one strands a real order that nothing
    is watching any more."""
    _restaurant(conn, 1, advertised=3900)
    _order(conn, 77, "preparing", code="NDLIVE01")
    _delivery(conn, 1, status, order_id=77, external_id="PDG-9")

    with pytest.raises(RuntimeError, match="accepted by a"):
        _upgrade(conn)


@pytest.mark.parametrize("order_status", ["completed", "cancelled"])
def test_an_accepted_delivery_on_a_finished_order_is_not_in_flight(
    conn, order_status
):
    """⚠️ THE SECOND DEPLOY THIS GUARD COST, ONE STATE ALONG FROM THE FIRST.

    A delivery stays `booked` until a callback moves it, and no callback ever
    arrives once the courier account it belonged to is gone — so a dispatch row
    can sit in `booked` months after its order was delivered or cancelled.
    There is no rider and no food, and refusing on it blocks the cutover on
    behalf of nobody.
    """
    _restaurant(conn, 1, advertised=3900)
    _order(conn, 11, order_status, code="NDH6XDSWC")
    _delivery(conn, 1, "booked", order_id=11, external_id="NDH6XDSWC")

    _upgrade(conn)

    assert conn.execute(text("SELECT self_delivery FROM restaurants")).scalar() == 1
    # Left exactly as it was: "booked" may be the truth about a delivery that
    # happened and was never called back, and inventing an outcome to tidy the
    # table would be worse than a stale row nothing reads.
    assert conn.execute(
        text("SELECT status FROM deliveries WHERE id = 1")
    ).scalar() == "booked"


def test_a_live_order_still_refuses_even_beside_a_finished_one(conn):
    """The partition, not a majority vote: one live order is enough."""
    _restaurant(conn, 1, advertised=3900)
    _order(conn, 11, "completed")
    _order(conn, 12, "out_for_delivery", code="NDLIVE02")
    _delivery(conn, 1, "booked", order_id=11)
    _delivery(conn, 2, "booked", order_id=12)

    with pytest.raises(RuntimeError, match="NDLIVE02"):
        _upgrade(conn)


def test_the_refusal_names_the_rows_rather_than_counting_them(conn):
    """⚠️ THE FAILURE THAT COST A DEPLOY WAS UNREADABLE AS WELL AS WRONG.

    "1 delivery/deliveries are still live" is not something anybody can act on
    from a deploy log: not which order, not which courier, not whether a rider
    existed. A guard that blocks a release owes the reader the row.
    """
    _restaurant(conn, 1, advertised=3900)
    _order(conn, 77, "preparing", code="NDLIVE03")
    _delivery(conn, 4, "picked_up", order_id=77, external_id="PDG-9")

    with pytest.raises(RuntimeError) as caught:
        _upgrade(conn)

    message = str(caught.value)
    assert "delivery #4" in message
    # The order's CODE, which is what the console and the diner both show —
    # `order_id` is an integer nobody outside the database can look up.
    assert "NDLIVE03" in message
    assert "picked_up" in message
    assert "preparing" in message
    assert "PDG-9" in message


@pytest.mark.parametrize("status", ["pending", "quoted"])
def test_a_dispatch_nobody_accepted_is_resolved_rather_than_blocking(conn, status):
    """⚠️ THE BUG THIS REVISION SHIPPED WITH, AND THE DEPLOY IT COST.

    `pending` is written in the same transaction as the order's status change,
    before any courier is asked; `quoted` means a price came back and nothing
    was booked on it. Neither is a rider carrying food — and on a platform with
    no `courier_accounts` row at all, neither could ever have become one.

    Blocking on them refused the cutover on behalf of nobody. Leaving them
    untouched would be worse than blocking: `uq_live_delivery_per_order` is
    partial on exactly these states, so the row would keep reading as live for
    an order that no courier will ever take.
    """
    _restaurant(conn, 1, advertised=3900)
    _order(conn, 77, "preparing")
    _delivery(conn, 1, status, order_id=77)

    _upgrade(conn)

    row = conn.execute(
        text("SELECT status, last_error FROM deliveries WHERE id = 1")
    ).one()
    assert row[0] == "failed"
    assert "README §145" in row[1]


def test_an_accepted_delivery_is_never_quietly_resolved(conn):
    """The other side of the same line: the migration refuses AND changes
    nothing. A guard that half-applied would be worse than either."""
    _restaurant(conn, 1, advertised=3900)
    _order(conn, 77, "preparing")
    _order(conn, 78, "preparing")
    _delivery(conn, 1, "pending", order_id=77)
    _delivery(conn, 2, "booked", order_id=78, external_id="PDG-9")

    with pytest.raises(RuntimeError):
        _upgrade(conn)

    rows = conn.execute(
        text("SELECT id, status FROM deliveries ORDER BY id")
    ).all()
    assert [tuple(r) for r in rows] == [(1, "pending"), (2, "booked")]


@pytest.mark.parametrize("status", ["delivered", "cancelled", "failed"])
def test_finished_deliveries_are_not_in_flight(conn, status):
    """The three terminal states. History must not block the cutover — only
    food somebody is currently holding does."""
    _restaurant(conn, 1, advertised=3900)
    _order(conn, 77, "completed")
    _delivery(conn, 1, status, order_id=77)

    _upgrade(conn)

    assert conn.execute(text("SELECT self_delivery FROM restaurants")).scalar() == 1


# ----------------------------------------------------------------- the move


def test_every_restaurant_ends_up_on_its_own_rider(conn):
    _restaurant(conn, 1, self_delivery=0, advertised=3900)
    _restaurant(conn, 2, self_delivery=1, fee=2000, advertised=3900)

    _upgrade(conn)

    rows = conn.execute(
        text("SELECT id, self_delivery FROM restaurants ORDER BY id")
    ).all()
    assert [tuple(r) for r in rows] == [(1, 1), (2, 1)]


def test_an_unset_fee_is_seeded_from_the_advertised_one(conn):
    """⚠️ NOT DEFAULTED TO ZERO, WHICH WOULD SILENTLY MAKE DELIVERY FREE.
    `delivery_fee_paise` is what the restaurant already advertises and what its
    diners were already being charged, so nobody's bill moves on the day this
    ships."""
    _restaurant(conn, 1, advertised=2500)

    _upgrade(conn)

    assert conn.execute(
        text("SELECT self_delivery_fee_paise FROM restaurants")
    ).scalar() == 2500


def test_the_seed_is_capped(conn):
    """`delivery_fee_paise` is unbounded — it was a courier's price — and the
    rider fee is capped at ₹30 everywhere else."""
    _restaurant(conn, 1, advertised=99_999)

    _upgrade(conn)

    assert conn.execute(
        text("SELECT self_delivery_fee_paise FROM restaurants")
    ).scalar() == 3000


def test_a_fee_somebody_already_chose_is_left_alone(conn):
    """Including zero. NULL means "never configured"; 0 means "free delivery,
    deliberately" — overwriting the second would re-decide somebody's pricing."""
    _restaurant(conn, 1, self_delivery=1, fee=0, advertised=3900)

    _upgrade(conn)

    assert conn.execute(
        text("SELECT self_delivery_fee_paise FROM restaurants")
    ).scalar() == 0


def test_courier_accounts_are_disabled_not_deleted(conn):
    """README §73's rule survives §145: coming out of rotation is configuration,
    never a reason to destroy credentials somebody attached."""
    conn.execute(text("INSERT INTO courier_accounts (id, enabled) VALUES (1, 1)"))
    _restaurant(conn, 1, advertised=3900)

    _upgrade(conn)

    rows = conn.execute(text("SELECT enabled FROM courier_accounts")).all()
    assert [tuple(r) for r in rows] == [(0,)]
