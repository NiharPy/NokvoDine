"""`d1f7c3a95e84` up and down, against a real engine.

Same approach as the two revisions before it: the chain cannot be replayed from
base on SQLite, so this runs the revision's own two functions over stub
prerequisites.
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
    / "d1f7c3a95e84_support_tickets.py"
)


def _revision():
    spec = importlib.util.spec_from_file_location("_support_rev", REVISION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def migrated():
    engine = create_engine("sqlite://")
    revision = _revision()
    with engine.connect() as conn:
        conn.execute(text("CREATE TABLE restaurants (id INTEGER PRIMARY KEY)"))
        conn.execute(text("CREATE TABLE orders (id INTEGER PRIMARY KEY)"))
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            revision.upgrade()
        yield conn, context, revision


def test_it_creates_the_table_and_the_support_contact(migrated):
    conn, _, _ = migrated
    inspector = inspect(conn)

    assert "support_tickets" in inspector.get_table_names()
    columns = {c["name"] for c in inspector.get_columns("restaurants")}
    assert {"support_name", "support_email"} <= columns


def test_the_penalty_query_has_an_index_to_read(migrated):
    """⚠️ THIS RUNS ON EVERY DISCOVERY SEARCH — the busiest read path in the
    product and the only one with no login in front of it. Without the index
    the first reputation signal in ranking is also a scan on it."""
    conn, _, _ = migrated
    names = {i["name"] for i in inspect(conn).get_indexes("support_tickets")}

    assert "ix_support_open_by_restaurant" in names


def test_downgrade_removes_exactly_what_upgrade_added(migrated):
    conn, context, revision = migrated
    with Operations.context(context):
        revision.downgrade()

    inspector = inspect(conn)
    assert "support_tickets" not in inspector.get_table_names()
    columns = {c["name"] for c in inspector.get_columns("restaurants")}
    assert not {"support_name", "support_email"} & columns


def test_the_model_and_the_migration_agree(migrated):
    import app.models  # noqa: F401
    from app.core.db import Base

    conn, _, _ = migrated
    migrated_cols = {
        c["name"]: bool(c["nullable"])
        for c in inspect(conn).get_columns("support_tickets")
    }
    model_cols = {
        c.name: c.nullable
        for c in Base.metadata.tables["support_tickets"].columns
    }
    assert migrated_cols == model_cols
