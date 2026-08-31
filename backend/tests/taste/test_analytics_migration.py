"""`e5b2d81a4c37` up and down.

One index, and the reason it exists rather than the fact that it does:
`diner_taste_edges` carries a single-column index on `source_restaurant_id` and
a `(diner_id, last_observed_at)` composite — both right for the per-diner read
path §26 built. Every aggregate in `app/taste/analytics.py` leads with the
restaurant and then narrows by node and time, on every console page load.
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
    / "e5b2d81a4c37_taste_analytics_index.py"
)
INDEX = "ix_diner_taste_edges_analytics"


def _revision():
    spec = importlib.util.spec_from_file_location("_taste_ix_rev", REVISION)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def migrated():
    engine = create_engine("sqlite://")
    revision = _revision()
    with engine.connect() as conn:
        conn.execute(
            text(
                "CREATE TABLE diner_taste_edges ("
                "id INTEGER PRIMARY KEY, diner_id INTEGER, node_key TEXT, "
                "source_restaurant_id INTEGER, last_observed_at TEXT)"
            )
        )
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            revision.upgrade()
        yield conn, context, revision


def test_the_index_leads_with_the_restaurant(migrated):
    """The column order is the whole point: every query filters by restaurant
    first. An index leading with `node_key` would be no help at all."""
    conn, _, _ = migrated

    found = {i["name"]: i for i in inspect(conn).get_indexes("diner_taste_edges")}

    assert INDEX in found
    assert found[INDEX]["column_names"] == [
        "source_restaurant_id",
        "node_key",
        "last_observed_at",
    ]


def test_it_is_not_unique(migrated):
    """One diner holds many concepts at one restaurant. A unique index here
    would refuse the second."""
    conn, _, _ = migrated
    found = {i["name"]: i for i in inspect(conn).get_indexes("diner_taste_edges")}

    # SQLite reports 0/1 rather than False/True through the inspector.
    assert not found[INDEX]["unique"]


def test_downgrade_removes_it(migrated):
    conn, context, revision = migrated
    with Operations.context(context):
        revision.downgrade()

    names = {i["name"] for i in inspect(conn).get_indexes("diner_taste_edges")}
    assert INDEX not in names
