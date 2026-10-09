"""`a3f1c82d9e45` up and down, against a real engine.

Same approach as `tests/wallet/test_migration.py`, and for the same reason: the
chain cannot be replayed from base on SQLite — an earlier revision renders JSONB
explicitly, which the SQLite compiler refuses — so the only offline way to
exercise THIS revision is to run its two functions against a database holding
just the table it touches.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

REVISION = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "a3f1c82d9e45_table_settlement.py"
)

NEW_COLUMNS = {"settlement_txnid", "settled_at", "settled_paise"}


def _revision():
    spec = importlib.util.spec_from_file_location("_settle_rev", REVISION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def engine():
    engine = create_engine("sqlite://")
    with engine.begin() as connection:
        connection.execute(
            text(
                "CREATE TABLE table_sittings ("
                "  id INTEGER PRIMARY KEY,"
                "  restaurant_id INTEGER NOT NULL,"
                "  table_id INTEGER NOT NULL,"
                "  opened_at DATETIME,"
                "  closed_at DATETIME,"
                "  closed_by_user_id INTEGER"
                ")"
            )
        )
        connection.execute(
            text(
                "INSERT INTO table_sittings (restaurant_id, table_id) "
                "VALUES (1, 1)"
            )
        )
    yield engine
    engine.dispose()


def _run(engine, which: str) -> None:
    module = _revision()
    with engine.begin() as connection:
        context = MigrationContext.configure(connection)
        with Operations.context(context):
            getattr(module, which)()


def test_upgrade_adds_three_nullable_columns_and_keeps_the_rows(engine):
    """⚠️ **NOT BACKFILLED, AND NULL IS NOT "UNPAID".** Every sitting that closed
    before §205 was settled round by round, so NULL means "never billed as a
    whole" — true of all of them and of every open table. The tab, not these
    columns, is what says whether money is owed.
    """
    _run(engine, "upgrade")

    columns = {c["name"] for c in inspect(engine).get_columns("table_sittings")}
    assert NEW_COLUMNS <= columns
    with engine.connect() as connection:
        row = connection.execute(
            text(
                "SELECT settlement_txnid, settled_at, settled_paise "
                "FROM table_sittings"
            )
        ).one()
    assert row == (None, None, None)


def test_the_txnid_is_unique_because_the_webhook_looks_a_sitting_up_by_it(engine):
    """⚠️ Two sittings sharing a txnid is two tables one capture could settle,
    and the one it picked would be whichever the query returned first."""
    _run(engine, "upgrade")

    indexes = inspect(engine).get_indexes("table_sittings")
    settlement = next(
        i for i in indexes if i["name"] == "uq_sitting_settlement_txnid"
    )
    # SQLite's inspector reports 1 rather than True here, which is the kind of
    # difference a strict identity check turns into a false failure.
    assert bool(settlement["unique"])
    assert settlement["column_names"] == ["settlement_txnid"]

    with engine.begin() as connection:
        connection.execute(
            text("UPDATE table_sittings SET settlement_txnid = 'tk1-2610-aaaa'")
        )
        connection.execute(
            text(
                "INSERT INTO table_sittings (restaurant_id, table_id) "
                "VALUES (1, 2)"
            )
        )
    with pytest.raises(Exception):
        with engine.begin() as connection:
            connection.execute(
                text(
                    "UPDATE table_sittings SET settlement_txnid = 'tk1-2610-aaaa' "
                    "WHERE table_id = 2"
                )
            )


def test_downgrade_drops_the_index_before_the_column(engine):
    """⚠️ §124 records alembic refusing an unnamed constraint emitted by
    `unique=True` on an `add_column` — and one that could not be dropped again in
    `downgrade()` even if it were accepted. A NAMED index can be, and this is
    the assertion that it is."""
    _run(engine, "upgrade")
    _run(engine, "downgrade")

    inspector = inspect(engine)
    columns = {c["name"] for c in inspector.get_columns("table_sittings")}
    assert not (NEW_COLUMNS & columns)
    assert not [
        i
        for i in inspector.get_indexes("table_sittings")
        if i["name"] == "uq_sitting_settlement_txnid"
    ]
