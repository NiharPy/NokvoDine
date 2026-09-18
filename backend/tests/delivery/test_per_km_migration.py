"""`d4b1c72ae905` — the rider fee becomes a rate per kilometre, README §146.

Same approach as `tests/delivery/test_in_house_migration.py` and for the same
reason: the chain cannot be replayed from base on SQLite, so this revision runs
against a database holding just the table it touches.

⚠️ TWO PROPERTIES, AND THE FIRST ONE IS ABOUT THE DEPLOY RATHER THAN THE DATA.
This revision ADDS a column and leaves `self_delivery_fee_paise` untouched,
because migrations run while the PREVIOUS release is still serving traffic —
see the revision's own docstring. A rename passes every test about values and
still takes the site down for the length of a deploy window, so "the old column
is still there and still holds what it held" is pinned here first.

⚠️ THE SECOND IS THAT NOTHING IS INVENTED AND NOTHING IS LOST. What is easy to
get wrong is the values — a NULL quietly becoming 0 (which would read as a
deliberate offer of free delivery), or a ₹25 flat fee surviving as ₹25 PER
KILOMETRE, which at eight kilometres is a ₹200 delivery charge on a ₹300 order.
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
    / "d4b1c72ae905_delivery_priced_per_km.py"
)


def _revision():
    spec = importlib.util.spec_from_file_location("_per_km_rev", REVISION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def conn():
    engine = create_engine("sqlite://")
    with engine.connect() as connection:
        connection.execute(text(
            "CREATE TABLE restaurants ("
            "  id INTEGER PRIMARY KEY, self_delivery BOOLEAN NOT NULL DEFAULT 1,"
            "  self_delivery_fee_paise INTEGER, delivery_fee_paise INTEGER)"
        ))
        yield connection


def _run(conn, direction="upgrade"):
    context = MigrationContext.configure(conn)
    with Operations.context(context):
        getattr(_revision(), direction)()


def _restaurant(conn, rid, *, fee=None):
    conn.execute(
        text(
            "INSERT INTO restaurants (id, self_delivery, self_delivery_fee_paise) "
            "VALUES (:id, 1, :fee)"
        ),
        {"id": rid, "fee": fee},
    )


def _rates(conn) -> list:
    return [
        row[0]
        for row in conn.execute(
            text("SELECT self_delivery_per_km_paise FROM restaurants ORDER BY id")
        )
    ]


def test_the_old_column_survives_so_the_running_release_keeps_working(conn):
    """⚠️ THE TEST THAT EXISTS BECAUSE THE FIRST VERSION RENAMED.

    `alembic upgrade head` runs BEFORE the new containers start, so for the
    length of a deploy the previous release queries this table with the old
    column named explicitly in every SELECT. Renaming it is `UndefinedColumn` on
    the ordering path — and permanent if the release then rolls its containers
    back, which `deploy.yml` does without reverting the schema.

    One release from now there will be a migration that drops it. Not this one.
    """
    _restaurant(conn, 1, fee=800)

    _run(conn)

    assert _rates(conn) == [800]
    old = conn.execute(
        text("SELECT self_delivery_fee_paise FROM restaurants")
    ).scalar()
    assert old == 800, "the previous release still reads this column"


def test_a_rate_under_the_cap_is_left_exactly_as_it_was(conn):
    """₹8 a delivery becomes ₹8 a kilometre. It is a real change to what a
    diner pays and there is no arithmetic that could make it not be one — so
    the migration copies the number across untouched rather than inventing a
    conversion factor nobody could explain."""
    _restaurant(conn, 1, fee=800)

    _run(conn)

    assert _rates(conn) == [800]


def test_anything_above_the_cap_is_brought_down_to_it(conn):
    """₹30 was the old per-delivery ceiling and is three times the new per-km
    one. Left alone it would be a rate the API itself would refuse, and at the
    edge of a delivery radius it is the largest bill on the platform."""
    _restaurant(conn, 1, fee=3000)
    _restaurant(conn, 2, fee=1001)
    _restaurant(conn, 3, fee=1000)

    _run(conn)

    assert _rates(conn) == [1000, 1000, 1000]


def test_null_stays_null(conn):
    """⚠️ NULL IS "NEVER CONFIGURED" AND 0 IS "FREE, DELIBERATELY". Collapsing
    the first into the second would tell the console a choice had been made and
    stop it ever asking — and this migration is the one place with a whole
    table's worth of NULLs to get that wrong on."""
    _restaurant(conn, 1, fee=None)

    _run(conn)

    assert _rates(conn) == [None]


def test_zero_stays_zero(conn):
    """The other half of the same distinction: a kitchen that chose free
    delivery keeps it, and is not re-asked."""
    _restaurant(conn, 1, fee=0)

    _run(conn)

    assert _rates(conn) == [0]


def test_the_downgrade_loses_nothing(conn):
    """⚠️ THE RENAME COULD NOT HAVE OFFERED THIS. A row capped from ₹25 to ₹10
    would have come back as ₹10, because the ₹25 was nowhere left to read.
    Adding a column instead leaves the original flat fee exactly where it was,
    so the previous release is restored rather than approximated."""
    _restaurant(conn, 1, fee=2500)

    _run(conn)
    _run(conn, "downgrade")

    restored = [
        row[0]
        for row in conn.execute(
            text("SELECT self_delivery_fee_paise FROM restaurants ORDER BY id")
        )
    ]
    assert restored == [2500]
    with pytest.raises(Exception):
        conn.execute(text("SELECT self_delivery_per_km_paise FROM restaurants"))
