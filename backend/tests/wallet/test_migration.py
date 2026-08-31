"""`c4e8b0a71f39` up and down, against a real engine.

Same approach as `tests/self_delivery/test_migration.py`, and for the same
reason: the chain cannot be replayed from base on SQLite — an earlier revision
renders JSONB explicitly, which the SQLite compiler refuses — so the only
offline way to exercise THIS revision is to run its two functions against a
database holding just the tables its foreign keys reference.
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
    / "c4e8b0a71f39_delivery_wallet.py"
)

NEW_TABLES = {"delivery_wallets", "delivery_wallet_entries", "wallet_topups"}

_ENTRY = (
    "INSERT INTO delivery_wallet_entries (wallet_id, restaurant_id, kind, "
    "amount_paise, balance_after_paise, payment_id, created_at) VALUES "
    "(1, 1, '{kind}', {amount}, 0, {payment}, '2026-01-01')"
)


def _revision():
    spec = importlib.util.spec_from_file_location("_wallet_rev", REVISION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def migrated():
    engine = create_engine("sqlite://")
    revision = _revision()
    with engine.connect() as conn:
        for ddl in (
            "CREATE TABLE restaurants (id INTEGER PRIMARY KEY)",
            "CREATE TABLE deliveries (id INTEGER PRIMARY KEY)",
        ):
            conn.execute(text(ddl))
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            revision.upgrade()
        yield conn, context, revision


def test_upgrade_creates_the_three_tables(migrated):
    conn, _, _ = migrated
    assert NEW_TABLES <= set(inspect(conn).get_table_names())


def test_no_column_is_added_to_restaurants(migrated):
    """⚠️ WHETHER A RESTAURANT IS ON THE PREPAID MODEL IS ANSWERED BY WHETHER IT
    HAS A WALLET ROW, not by a flag. A boolean would have to be backfilled, and
    backfilling it wrong is how every restaurant on the platform stops
    dispatching on release day."""
    conn, _, _ = migrated
    assert {c["name"] for c in inspect(conn).get_columns("restaurants")} == {"id"}


def test_one_wallet_per_restaurant(migrated):
    conn, _, _ = migrated
    conn.execute(text(
        "INSERT INTO delivery_wallets (restaurant_id, balance_paise, "
        "created_at, updated_at) VALUES (1, 0, '2026-01-01', '2026-01-01')"
    ))
    with pytest.raises(Exception, match="UNIQUE"):
        conn.execute(text(
            "INSERT INTO delivery_wallets (restaurant_id, balance_paise, "
            "created_at, updated_at) VALUES (1, 0, '2026-01-01', '2026-01-01')"
        ))


def test_a_payment_id_can_only_be_credited_once(migrated):
    """The idempotency, at the database rather than in the handler. A webhook
    that is redelivered while the first is still in flight does not get to race
    past an application-level check."""
    conn, _, _ = migrated
    conn.execute(text(_ENTRY.format(kind="topup", amount=50000, payment="'pay_A'")))

    with pytest.raises(Exception, match="UNIQUE"):
        conn.execute(
            text(_ENTRY.format(kind="topup", amount=50000, payment="'pay_A'"))
        )


def test_debits_carrying_no_payment_id_do_not_collide(migrated):
    """A plain unique constraint, not a partial index: both dialects treat
    NULLs as distinct, so every debit ever written coexists."""
    conn, _, _ = migrated
    for _ in range(4):
        conn.execute(
            text(_ENTRY.format(kind="debit", amount=-9400, payment="NULL"))
        )

    rows = conn.execute(
        text("SELECT count(*) FROM delivery_wallet_entries")
    ).scalar_one()
    assert rows == 4


def test_one_topup_per_razorpay_order(migrated):
    conn, _, _ = migrated
    stmt = (
        "INSERT INTO wallet_topups (restaurant_id, razorpay_order_id, "
        "amount_paise, status, created_at, updated_at) VALUES "
        "(1, 'order_A', 50000, 'pending', '2026-01-01', '2026-01-01')"
    )
    conn.execute(text(stmt))
    with pytest.raises(Exception, match="UNIQUE"):
        conn.execute(text(stmt))


def test_downgrade_removes_exactly_what_upgrade_added(migrated):
    conn, context, revision = migrated
    with Operations.context(context):
        revision.downgrade()

    inspector = inspect(conn)
    assert not NEW_TABLES & set(inspector.get_table_names())
    assert {"restaurants", "deliveries"} <= set(inspector.get_table_names())


def test_the_models_and_the_migration_agree(migrated):
    """A column added to one and not the other is a 500 on the first write."""
    import app.models  # noqa: F401
    from app.core.db import Base

    conn, _, _ = migrated
    inspector = inspect(conn)
    for name in sorted(NEW_TABLES):
        migrated_cols = {
            c["name"]: bool(c["nullable"]) for c in inspector.get_columns(name)
        }
        model_cols = {
            c.name: c.nullable for c in Base.metadata.tables[name].columns
        }
        assert migrated_cols == model_cols, name
