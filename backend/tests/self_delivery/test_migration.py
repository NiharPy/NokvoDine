"""`b7f4a1c93de2` up and down, against a real engine.

WHY THIS EXISTS RATHER THAN `alembic upgrade head` IN CI. The chain cannot be
replayed from base on SQLite — an earlier revision renders JSONB explicitly,
which the SQLite compiler refuses — so the only offline way to exercise THIS
revision is to run its two functions against a database holding just the tables
its foreign keys and `add_column`s reference. That is a narrower claim than a
full replay and it is the one that matters here: the ops compile, the names
match, and `downgrade` removes exactly what `upgrade` added.

THE PARTIAL INDEX IS THE POINT. `uq_live_run_per_order` is what stops two
people carrying the same food, and a partial unique index is dialect-specific
enough that "it worked in the model" is not evidence. The behaviour is asserted
here rather than the DDL text: terminal runs may pile up on one order, a second
LIVE one may not.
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
    / "b7f4a1c93de2_self_delivery_runs.py"
)

NEW_TABLES = {
    "delivery_partners",
    "delivery_runs",
    "delivery_pings",
    "order_feedback",
}

_RUN = (
    "INSERT INTO delivery_runs (order_id, restaurant_id, token_hash, status, "
    "expires_at, offered_at, created_at, updated_at) VALUES "
    "(1, 1, '{token}', '{status}', '2026-01-01', '2026-01-01', "
    "'2026-01-01', '2026-01-01')"
)


def _revision():
    spec = importlib.util.spec_from_file_location("_rev_under_test", REVISION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def migrated():
    """A connection with the revision applied over stub prerequisites."""
    engine = create_engine("sqlite://")
    revision = _revision()
    with engine.connect() as conn:
        # Only what the revision actually references.
        for ddl in (
            "CREATE TABLE restaurants (id INTEGER PRIMARY KEY)",
            "CREATE TABLE orders (id INTEGER PRIMARY KEY)",
            "CREATE TABLE whatsapp_accounts (id INTEGER PRIMARY KEY)",
        ):
            conn.execute(text(ddl))
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            revision.upgrade()
        yield conn, context, revision


def test_upgrade_creates_four_tables_and_two_columns(migrated):
    conn, _, _ = migrated
    inspector = inspect(conn)

    assert NEW_TABLES <= set(inspector.get_table_names())
    assert "tracking_token_hash" in {
        c["name"] for c in inspector.get_columns("orders")
    }
    assert "tracking_flow_id" in {
        c["name"] for c in inspector.get_columns("whatsapp_accounts")
    }


def test_one_live_rider_per_order_and_history_beside_it(migrated):
    """⚠️ The invariant the partial index exists for.

    Re-offering an order after a rider gives up is a legitimate second row —
    that is why `delivery_runs` is one row per attempt rather than one per
    order. Two people carrying the same food at once is not something a retry,
    a double-tapped console or a redelivered webhook may produce.
    """
    conn, _, _ = migrated

    # Any number of finished attempts on one order.
    conn.execute(text(_RUN.format(token="a", status="delivered")))
    conn.execute(text(_RUN.format(token="b", status="cancelled")))
    # ...and exactly one live one.
    conn.execute(text(_RUN.format(token="c", status="offered")))

    with pytest.raises(Exception, match="UNIQUE"):
        conn.execute(text(_RUN.format(token="d", status="started")))


def test_the_index_predicate_matches_the_models_definition():
    """One live-set definition, or the database permits what the model forbids.

    `LIVE_RUN` is what the offer path filters on and the index predicate is
    what actually stops a second rider. If they drift, the disagreement shows
    up as a duplicate delivery rather than as an error.
    """
    from app.models.self_delivery import LIVE_RUN

    revision = _revision()
    for status in LIVE_RUN:
        assert f"'{status.value}'" in revision._LIVE
    assert revision._LIVE.count(",") == len(LIVE_RUN) - 1


def test_downgrade_removes_exactly_what_upgrade_added(migrated):
    conn, context, revision = migrated

    conn.execute(text("DELETE FROM delivery_runs"))
    with Operations.context(context):
        revision.downgrade()

    inspector = inspect(conn)
    assert not NEW_TABLES & set(inspector.get_table_names())
    assert "tracking_token_hash" not in {
        c["name"] for c in inspector.get_columns("orders")
    }
    assert "tracking_flow_id" not in {
        c["name"] for c in inspector.get_columns("whatsapp_accounts")
    }


def test_it_compiles_for_postgres_with_the_partial_predicate_intact():
    """The dialect that actually serves traffic.

    A partial unique index is the one construct here that a SQLite pass does
    not vouch for, so the rendered Postgres DDL is checked for the WHERE clause
    that makes it partial. Without it this is a plain unique index and the
    second attempt at a failed delivery becomes impossible to record.
    """
    rendered: list[str] = []

    class _Buffer:
        def write(self, chunk: str) -> None:
            rendered.append(chunk)

        def flush(self) -> None:
            pass

    context = MigrationContext.configure(
        dialect_name="postgresql",
        opts={"as_sql": True, "output_buffer": _Buffer()},
    )
    with Operations.context(context):
        _revision().upgrade()

    sql = "".join(rendered)
    assert (
        "CREATE UNIQUE INDEX uq_live_run_per_order ON delivery_runs (order_id) "
        "WHERE status IN ('offered','started')" in sql
    )
