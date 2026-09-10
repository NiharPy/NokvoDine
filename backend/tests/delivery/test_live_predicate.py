"""The index that stops two couriers carrying the same food.

Not in `tests/cart/test_postgres_constraints.py`, which is where it was
first written: that file is skipped without a Postgres connection, and
this asserts nothing about a live database. It reads the model. A guard
that only runs on one developer's machine is not a guard.
"""

from __future__ import annotations



def test_the_live_delivery_predicate_matches_the_models_definition():
    """⚠️ ONE LIVE-SET DEFINITION, OR THE DATABASE PERMITS WHAT THE MODEL FORBIDS.

    `uq_live_delivery_per_order` is what actually stops two couriers carrying
    the same food, and its predicate is a hand-written SQL STRING sitting a few
    lines from `LIVE`, the tuple every query filters on. Nothing connects them.
    Add a state to `DeliveryStatus`, put it in `LIVE`, forget the string, and
    the index silently stops covering it — the disagreement then shows up as a
    duplicate booking somebody paid for, not as an error.

    `tests/self_delivery/test_migration.py` already pins exactly this for
    `delivery_runs`, the IN-HOUSE rider table. This is its sibling on the paid
    path, which had no such test at all.
    """
    from app.models.delivery import LIVE, Delivery

    index = next(
        arg
        for arg in Delivery.__table_args__
        if getattr(arg, "name", None) == "uq_live_delivery_per_order"
    )
    for dialect in ("sqlite_where", "postgresql_where"):
        predicate = str(index.dialect_options[dialect.split("_")[0]]["where"])
        named = {
            part.strip().strip("'")
            for part in predicate.split("(")[-1].rstrip(")").split(",")
        }
        assert named == {status.value for status in LIVE}, (
            f"{dialect} lists {named}, LIVE is "
            f"{ {status.value for status in LIVE} }"
        )
