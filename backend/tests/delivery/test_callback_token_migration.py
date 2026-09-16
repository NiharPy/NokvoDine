"""`d4a1c7e93b58` up and down, against a real engine.

Same approach as `tests/wallet/test_migration.py` and for the same reason: the
chain cannot be replayed from base on SQLite, so this revision is run against a
database holding just the table it alters.

⚠️ THE PROPERTY WORTH A TEST IS THE ONE THE COLUMN EXISTS FOR: two accounts
cannot share a token, and every account that has none coexists. A unique
constraint that also refused NULLs would mean nothing could be migrated without
minting a live URL for every restaurant at once.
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
    / "d4a1c7e93b58_courier_callback_token.py"
)

_ACCOUNT = (
    "INSERT INTO courier_accounts (id, restaurant_id, provider, callback_token) "
    "VALUES ({id}, {restaurant}, 'pidge', {token})"
)


def _revision():
    spec = importlib.util.spec_from_file_location("_callback_rev", REVISION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def migrated():
    engine = create_engine("sqlite://")
    revision = _revision()
    with engine.connect() as conn:
        conn.execute(text(
            "CREATE TABLE courier_accounts ("
            "id INTEGER PRIMARY KEY, restaurant_id INTEGER, provider VARCHAR(32))"
        ))
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            revision.upgrade()
        yield conn, context, revision


def _columns(conn):
    return {c["name"] for c in inspect(conn).get_columns("courier_accounts")}


def test_upgrade_adds_the_column(migrated):
    conn, _, _ = migrated
    assert "callback_token" in _columns(conn)


def test_two_accounts_cannot_share_a_token(migrated):
    """⚠️ A SHARED TOKEN WOULD MAKE TENANT RESOLUTION A COIN FLIP, which is
    exactly what this column exists to stop being one."""
    conn, _, _ = migrated
    conn.execute(text(_ACCOUNT.format(id=1, restaurant=1, token="'tok'")))

    with pytest.raises(Exception, match="UNIQUE"):
        conn.execute(text(_ACCOUNT.format(id=2, restaurant=2, token="'tok'")))


def test_every_account_without_one_coexists(migrated):
    """Nothing is backfilled — a token is a credential, and minting one for an
    account nobody asked for creates a live URL no one knows exists. So NULL
    has to repeat freely, which it does under a unique constraint in SQL."""
    conn, _, _ = migrated
    for row in (1, 2, 3):
        conn.execute(text(_ACCOUNT.format(id=row, restaurant=row, token="NULL")))

    count = conn.execute(text("SELECT COUNT(*) FROM courier_accounts")).scalar()
    assert count == 3


def test_downgrade_takes_it_away_again(migrated):
    conn, context, revision = migrated
    with Operations.context(context):
        revision.downgrade()

    assert "callback_token" not in _columns(conn)
