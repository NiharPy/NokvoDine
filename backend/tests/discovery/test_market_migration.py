"""`a3d6e02f71b8` up and down, against a real engine.

Same harness and same reasoning as `tests/self_delivery/test_migration.py`: the
chain cannot be replayed from base on SQLite, so this runs the revision's two
functions over a stub of the one table it touches. A narrower claim than a full
replay, and the one that matters — the ops compile, the names match, and
`downgrade` removes exactly what `upgrade` added.

⚠️ THE INDEX IS WHY THIS IS WORTH A TEST. `/api/discovery/market` finds every
candidate with a bounding-box predicate on (latitude, longitude), on a public
page load. If the index name or column order drifts from
`Restaurant.__table_args__`, nothing fails — the marketplace just quietly scans
the whole table, which is the version of this feature that gets switched off.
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
    / "a3d6e02f71b8_marketplace.py"
)
INDEX = "ix_restaurants_coords"


def _revision():
    spec = importlib.util.spec_from_file_location("_market_rev", REVISION)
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
                "CREATE TABLE restaurants ("
                "id INTEGER PRIMARY KEY, latitude FLOAT, longitude FLOAT)"
            )
        )
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            revision.upgrade()
        yield conn, context, revision


def test_upgrade_adds_the_cover_and_the_box_index(migrated):
    conn, _, _ = migrated
    inspector = inspect(conn)

    columns = {c["name"] for c in inspector.get_columns("restaurants")}
    assert "cover_image_url" in columns

    indexes = {i["name"]: i["column_names"] for i in inspector.get_indexes("restaurants")}
    assert indexes[INDEX] == ["latitude", "longitude"]


def test_the_cover_is_nullable_so_every_existing_row_is_already_correct(migrated):
    """A required column here would need a value for every restaurant already
    on the platform, invented by whoever ran the migration."""
    conn, _, _ = migrated
    conn.execute(text("INSERT INTO restaurants (id) VALUES (1)"))

    assert conn.execute(
        text("SELECT cover_image_url FROM restaurants WHERE id = 1")
    ).scalar() is None


def test_the_index_matches_the_models_definition():
    """⚠️ THE FAILURE MODE IS SILENT. A name or column order that drifts from
    the model does not raise — the query simply stops using the index."""
    from app.models import Restaurant

    declared = {i.name: [c.name for c in i.columns] for i in Restaurant.__table__.indexes}
    assert declared[INDEX] == ["latitude", "longitude"]


def test_downgrade_removes_exactly_what_upgrade_added(migrated):
    conn, context, revision = migrated
    with Operations.context(context):
        revision.downgrade()

    inspector = inspect(conn)
    assert "cover_image_url" not in {
        c["name"] for c in inspector.get_columns("restaurants")
    }
    assert INDEX not in {i["name"] for i in inspector.get_indexes("restaurants")}
