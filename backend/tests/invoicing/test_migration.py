"""`b6f1e83c07d4` up and down, against a real engine.

Same harness as `tests/self_delivery/test_migration.py` and
`tests/discovery/test_market_migration.py`: the chain cannot be replayed from
base on SQLite, so this runs the revision's two functions over stubs of the
tables it references.

⚠️ `uq_invoice_series` IS WHAT THIS FILE IS FOR. The application allocates
`max(number) + 1`, which two concurrent completions read identically — the
constraint is what makes the second one lose and retry rather than write a
duplicate. Asserted here as BEHAVIOUR (a second insert fails) rather than as
DDL text, because a constraint that exists in the migration and not in the
database is exactly the failure this would otherwise miss.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text
from sqlalchemy.exc import IntegrityError

REVISION = (
    Path(__file__).resolve().parents[2]
    / "alembic"
    / "versions"
    / "b6f1e83c07d4_gst_invoices.py"
)

_INVOICE = (
    "INSERT INTO invoices (restaurant_id, order_id, number, financial_year, "
    "issued_at, supplied_at, supplier_legal_name, supplier_trade_name, "
    "supplier_address, supplier_gstin, supplier_state_code, taxable_paise, "
    "cgst_paise, sgst_paise, total_paise, tax_rate_percent) VALUES "
    "(1, {order}, {number}, '{year}', '2026-09-01', '2026-09-01', 'A LLP', "
    "'A', 'Somewhere', '36AAPFU0939F1ZW', '36', 100, 5, 5, 110, 5.0)"
)


def _revision():
    spec = importlib.util.spec_from_file_location("_gst_rev", REVISION)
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
            "CREATE TABLE orders (id INTEGER PRIMARY KEY)",
            "CREATE TABLE menu_items (id INTEGER PRIMARY KEY)",
        ):
            conn.execute(text(ddl))
        context = MigrationContext.configure(conn)
        with Operations.context(context):
            revision.upgrade()
        yield conn, context, revision


def test_upgrade_creates_the_tables_and_the_columns(migrated):
    conn, _, _ = migrated
    inspector = inspect(conn)

    assert {"invoices", "invoice_lines"} <= set(inspector.get_table_names())
    restaurant_columns = {c["name"] for c in inspector.get_columns("restaurants")}
    assert {
        "gstin",
        "legal_name",
        "registered_address",
        "state_code",
        "sac_code",
    } <= restaurant_columns
    assert "hsn_code" in {c["name"] for c in inspector.get_columns("menu_items")}


def test_the_series_constraint_actually_refuses_a_duplicate(migrated):
    """⚠️ ASSERTED AS BEHAVIOUR, NOT AS DDL TEXT. A constraint present in the
    migration file and absent from the database is precisely what a
    name-matching test would miss, and it is the invariant the whole numbering
    scheme rests on."""
    conn, _, _ = migrated
    conn.execute(text(_INVOICE.format(order=1, number=1, year="2026-27")))

    with pytest.raises(IntegrityError):
        conn.execute(text(_INVOICE.format(order=2, number=1, year="2026-27")))


def test_the_same_number_is_free_in_a_different_year(migrated):
    """The series restarts each financial year — the constraint must permit
    that or every 1 April would be an outage."""
    conn, _, _ = migrated
    conn.execute(text(_INVOICE.format(order=1, number=1, year="2026-27")))
    conn.execute(text(_INVOICE.format(order=2, number=1, year="2027-28")))


def test_one_document_per_order(migrated):
    """A second tax invoice for one supply is a duplicate, not a correction."""
    conn, _, _ = migrated
    conn.execute(text(_INVOICE.format(order=1, number=1, year="2026-27")))

    with pytest.raises(IntegrityError):
        conn.execute(text(_INVOICE.format(order=1, number=2, year="2026-27")))


def test_sac_defaults_so_the_common_case_needs_no_configuration(migrated):
    conn, _, _ = migrated
    conn.execute(text("INSERT INTO restaurants (id) VALUES (1)"))

    assert conn.execute(
        text("SELECT sac_code FROM restaurants WHERE id = 1")
    ).scalar() == "996331"


def test_the_gst_columns_are_nullable_so_existing_rows_stay_valid(migrated):
    """A restaurant without a GSTIN keeps taking orders — it gets receipts
    rather than tax invoices, which is deliberate behaviour, not degraded."""
    conn, _, _ = migrated
    conn.execute(text("INSERT INTO restaurants (id) VALUES (2)"))

    assert conn.execute(
        text("SELECT gstin FROM restaurants WHERE id = 2")
    ).scalar() is None


def test_downgrade_removes_exactly_what_upgrade_added(migrated):
    conn, context, revision = migrated
    with Operations.context(context):
        revision.downgrade()

    inspector = inspect(conn)
    assert "invoices" not in inspector.get_table_names()
    assert "invoice_lines" not in inspector.get_table_names()
    assert "gstin" not in {c["name"] for c in inspector.get_columns("restaurants")}
    assert "hsn_code" not in {c["name"] for c in inspector.get_columns("menu_items")}
