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
        connection.execute(text(
            "CREATE TABLE deliveries ("
            "  id INTEGER PRIMARY KEY, status VARCHAR(20))"
        ))
        connection.execute(text(
            "CREATE TABLE courier_accounts ("
            "  id INTEGER PRIMARY KEY, enabled BOOLEAN)"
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


def test_it_refuses_while_food_is_still_with_a_courier(conn):
    """A booked delivery is a rider already driving. Turning the dispatcher off
    underneath one strands a real order that nothing is watching any more."""
    _restaurant(conn, 1, advertised=3900)
    conn.execute(text("INSERT INTO deliveries (id, status) VALUES (1, 'booked')"))

    with pytest.raises(RuntimeError, match="still live"):
        _upgrade(conn)


@pytest.mark.parametrize("status", ["delivered", "cancelled", "failed"])
def test_finished_deliveries_are_not_in_flight(conn, status):
    """The three terminal states. History must not block the cutover — only
    food somebody is currently holding does."""
    _restaurant(conn, 1, advertised=3900)
    conn.execute(
        text("INSERT INTO deliveries (id, status) VALUES (1, :s)"), {"s": status}
    )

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
