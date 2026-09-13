"""`e41a7c9b8d35` and `c58d3f0a6b17` up and down, against a real engine.

Same approach as `tests/wallet/test_migration.py`, and for the same reason: the
chain cannot be replayed from base on SQLite — an earlier revision renders JSONB
explicitly, which the SQLite compiler refuses — so the only offline way to
exercise THESE revisions is to run their functions against a database holding
just the tables their foreign keys reference.

⚠️ THE POINT OF THE SECOND HALF OF THIS FILE IS THE PARTIAL INDEX. It is the
only thing standing between a redelivered webhook and a restaurant charged
twice, and a partial unique index is easy to write in a way that silently
permits what it was meant to forbid. So it is asserted here against DDL that
alembic actually executed, not against the model's opinion of itself.
"""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, text

VERSIONS = Path(__file__).resolve().parents[2] / "alembic" / "versions"
GATEWAY = VERSIONS / "e41a7c9b8d35_gateway_neutral_subscriptions.py"
CHARGES = VERSIONS / "c58d3f0a6b17_subscription_charges.py"

#: What the gateway revision adds to `subscriptions`.
ADDED = {
    "gateway",
    "mandate_id",
    "mandate_txnid",
    "mandate_instrument",
    "mandate_registered_at",
    "mandate_seq_no",
    "next_debit_on",
}
#: What it takes away. Safe only because Razorpay never ran — see the revision.
DROPPED = {"razorpay_subscription_id", "razorpay_short_url"}

#: The shape `b83e15c7a204` left behind, which the gateway revision edits. Only
#: the columns these two revisions touch or reference need to be real.
_SUBSCRIPTIONS = """
CREATE TABLE subscriptions (
    id INTEGER PRIMARY KEY,
    restaurant_id INTEGER NOT NULL UNIQUE REFERENCES restaurants(id),
    plan_code VARCHAR(32) NOT NULL,
    status VARCHAR(32) NOT NULL DEFAULT 'pending_mandate',
    term_months INTEGER NOT NULL,
    term_started_at TIMESTAMP,
    term_ends_at TIMESTAMP,
    razorpay_subscription_id VARCHAR(64) UNIQUE,
    razorpay_short_url VARCHAR(500),
    last_charge_at TIMESTAMP,
    last_charge_paise BIGINT,
    charges_collected INTEGER NOT NULL DEFAULT 0,
    past_due_since TIMESTAMP,
    last_checked_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL,
    updated_at TIMESTAMP NOT NULL
)
"""

_PLANS = """
CREATE TABLE plans (
    code VARCHAR(32) PRIMARY KEY,
    razorpay_plan_id VARCHAR(64),
    razorpay_amount_paise BIGINT,
    synced_at TIMESTAMP,
    created_at TIMESTAMP NOT NULL
)
"""

_CHARGE = (
    "INSERT INTO subscription_charges (subscription_id, cycle_index, "
    "attempt_no, amount_paise, txnid, debit_on, status, gateway_payment_id, "
    "attempts, created_at, updated_at) VALUES "
    "({sub}, {cycle}, {attempt}, 750000, '{txnid}', '2026-10-01', "
    "'{status}', {payment}, 0, '2026-09-12', '2026-09-12')"
)


def _load(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _charge(conn, *, sub=1, cycle=2, attempt=1, txnid="nk1", status="scheduled",
            payment=None):
    conn.execute(
        text(
            _CHARGE.format(
                sub=sub,
                cycle=cycle,
                attempt=attempt,
                txnid=txnid,
                status=status,
                payment="NULL" if payment is None else f"'{payment}'",
            )
        )
    )


@pytest.fixture
def migrated():
    """Both revisions applied, on a database holding only their references."""
    engine = create_engine("sqlite://")
    gateway = _load(GATEWAY, "_gateway_rev")
    charges = _load(CHARGES, "_charges_rev")

    with engine.connect() as conn:
        conn.execute(text("PRAGMA foreign_keys=ON"))
        conn.execute(text("CREATE TABLE restaurants (id INTEGER PRIMARY KEY)"))
        conn.execute(text(_SUBSCRIPTIONS))
        conn.execute(text(_PLANS))
        # The index the gateway revision drops before the column it covers.
        conn.execute(
            text(
                "CREATE INDEX ix_subscriptions_razorpay_subscription_id "
                "ON subscriptions (razorpay_subscription_id)"
            )
        )
        conn.execute(text("INSERT INTO restaurants (id) VALUES (1), (2)"))

        context = MigrationContext.configure(conn)
        with Operations.context(context):
            gateway.upgrade()
            charges.upgrade()

        # One subscription for the charge rows to hang off. Inserted AFTER the
        # migration because `batch_alter_table` rebuilds the table on SQLite,
        # and because the point here is the charge ledger, not the reshape.
        conn.execute(
            text(
                "INSERT INTO subscriptions (id, restaurant_id, plan_code, "
                "status, term_months, charges_collected, mandate_seq_no, "
                "gateway, created_at, updated_at) VALUES (1, 1, 'growth_12', "
                "'active', 12, 1, 1, 'payu', '2026-09-12', '2026-09-12')"
            )
        )
        yield conn, context, (gateway, charges)


# --------------------------------------------------------------- the reshape


def test_the_razorpay_columns_are_gone_and_the_neutral_ones_arrive(migrated):
    conn, _, _ = migrated
    columns = {c["name"] for c in inspect(conn).get_columns("subscriptions")}
    assert ADDED <= columns
    assert not (DROPPED & columns)


def test_gateway_defaults_to_payu_for_a_row_that_predates_it(migrated):
    """⚠️ The reason `gateway` is NOT NULL with a server default.

    Every subscription in existence predates PayU. A nullable column would
    leave them holding NULL, which nothing downstream could interpret.
    """
    conn, _, _ = migrated
    conn.execute(
        text(
            "INSERT INTO subscriptions (restaurant_id, plan_code, status, "
            "term_months, charges_collected, mandate_seq_no, created_at, "
            "updated_at) VALUES (2, 'basic_1', 'pending_mandate', 1, 0, 1, "
            "'2026-09-12', '2026-09-12')"
        )
    )
    got = conn.execute(
        text("SELECT gateway FROM subscriptions WHERE restaurant_id = 2")
    ).scalar()
    assert got == "payu"


def test_the_plans_table_is_dropped(migrated):
    conn, _, _ = migrated
    assert "plans" not in inspect(conn).get_table_names()


def test_downgrade_restores_the_shape(migrated):
    """The policy demands a real `downgrade()`; this is what "real" means.

    It restores the SHAPE. It cannot restore values, and nothing here pretends
    otherwise — see the revision's own warning.
    """
    conn, context, (gateway, charges) = migrated
    with Operations.context(context):
        charges.downgrade()
        gateway.downgrade()

    names = inspect(conn).get_table_names()
    assert "plans" in names
    assert "subscription_charges" not in names
    columns = {c["name"] for c in inspect(conn).get_columns("subscriptions")}
    assert DROPPED <= columns
    assert not (ADDED & columns)


# ------------------------------------------------------------ the money guard


def test_two_live_attempts_on_one_cycle_are_refused(migrated):
    """⚠️ THE ONE THAT MATTERS. See the revision docstring.

    Two reconciler ticks must not both open an attempt for October, because
    both would then be submitted and PayU would debit twice. The second insert
    has to fail in the DATABASE — an application check cannot win this race.
    """
    from sqlalchemy.exc import IntegrityError

    conn, _, _ = migrated
    _charge(conn, txnid="nk1-a", status="scheduled")
    with pytest.raises(IntegrityError):
        _charge(conn, attempt=2, txnid="nk1-b", status="scheduled")


@pytest.mark.parametrize(
    "first", ["scheduled", "notified", "submitted", "pending", "captured"]
)
def test_every_live_status_occupies_the_cycle(migrated, first):
    """The predicate must cover the whole pre-capture path, not just `captured`.

    Guarding `captured` alone would let two attempts reach PayU and only fail
    to RECORD the second — money gone twice, database serene.
    """
    from sqlalchemy.exc import IntegrityError

    conn, _, _ = migrated
    _charge(conn, txnid="nk1-a", status=first)
    with pytest.raises(IntegrityError):
        _charge(conn, attempt=2, txnid="nk1-b", status="scheduled")


def test_a_failed_attempt_frees_the_cycle_for_a_retry(migrated):
    """And this is why it cannot be a plain UNIQUE(subscription_id, cycle)."""
    conn, _, _ = migrated
    _charge(conn, txnid="nk1-a", status="failed")
    _charge(conn, attempt=2, txnid="nk1-b", status="scheduled")
    total = conn.execute(text("SELECT count(*) FROM subscription_charges")).scalar()
    assert total == 2


def test_many_failures_do_not_collide_with_each_other(migrated):
    conn, _, _ = migrated
    for n in range(4):
        _charge(conn, attempt=n + 1, txnid=f"nk1-{n}", status="failed")
    total = conn.execute(text("SELECT count(*) FROM subscription_charges")).scalar()
    assert total == 4


def test_a_redelivered_payment_id_is_refused(migrated):
    """`uq_charge_payment` — `uq_wallet_entry_payment`'s lesson, restated."""
    from sqlalchemy.exc import IntegrityError

    conn, _, _ = migrated
    _charge(conn, txnid="nk1-a", status="captured", payment="4030")
    with pytest.raises(IntegrityError):
        _charge(conn, cycle=3, txnid="nk1-b", status="captured", payment="4030")


def test_unsubmitted_rows_all_hold_a_null_payment_id(migrated):
    """NULLs are distinct, so `uq_charge_payment` does not forbid the many
    rows that have not been submitted yet — the behaviour `uq_topup_order`
    already relies on."""
    conn, _, _ = migrated
    for n in range(3):
        _charge(conn, cycle=n + 2, txnid=f"nk1-{n}", status="scheduled")
    total = conn.execute(text("SELECT count(*) FROM subscription_charges")).scalar()
    assert total == 3


def test_a_reused_txnid_is_refused(migrated):
    from sqlalchemy.exc import IntegrityError

    conn, _, _ = migrated
    _charge(conn, txnid="nk1-a", status="failed")
    with pytest.raises(IntegrityError):
        _charge(conn, cycle=3, txnid="nk1-a", status="scheduled")


def test_the_migration_predicate_matches_the_model(migrated):
    """⚠️ THE CHECK THAT THE DUPLICATION NEEDS.

    The revision writes its predicate out by hand rather than importing
    `CHARGE_LIVE`, so that a status added later cannot retroactively change
    what an applied revision built. That freedom costs a way for the two to
    drift, and this is it: the model's own list must describe the index the
    migration actually created.
    """
    from app.models.subscription import CHARGE_LIVE, ChargeStatus

    conn, _, _ = migrated
    sql = conn.execute(
        text(
            "SELECT sql FROM sqlite_master WHERE type='index' "
            "AND name='uq_charge_live'"
        )
    ).scalar()

    for status in ChargeStatus:
        if status in CHARGE_LIVE:
            assert f"'{status.value}'" in sql, f"{status.value} missing from index"
        else:
            assert f"'{status.value}'" not in sql, f"{status.value} wrongly in index"


def test_every_charge_status_is_classified():
    """A status that is neither live nor `failed` would silently widen what may
    be double-submitted, and would do it without touching this file."""
    from app.models.subscription import CHARGE_LIVE, ChargeStatus

    unclassified = [
        s.value for s in ChargeStatus if s not in CHARGE_LIVE and s.value != "failed"
    ]
    assert unclassified == []
