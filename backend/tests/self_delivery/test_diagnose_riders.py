"""`python -m app.diagnose riders` — can an order actually reach a door?

⚠️ THIS TASK EXISTS BECAUSE NOTHING COULD ANSWER THAT QUESTION, and these tests
exist because a diagnostic nobody has exercised is a diagnostic that reports
whatever it happens to report. Every one below sets up a real failure and checks
that the task NAMES it — an exit code alone would not have caught the two early
returns that made `diagnose courier` useless the day README §145 shipped.

The gates, in the order an order passes through them:

    1. the restaurant is on self-delivery
    2. it has an active rider
    3. the rider is told                 template, then the console's button
    4. the rider starts                  offered -> started
    5. the handset reports a position    pings, or a blank map for the diner

⚠️ GATE 5 IS WHY THIS FILE IS WORTH ITS LENGTH. Location is a permission on
somebody else's phone. A rider who taps "Block" delivers the food perfectly, and
the only evidence anywhere is an absence — a started run with no pings behind
it. Nothing raises and nothing is logged, so if this task does not say it, no
part of the system ever will.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.diagnose import _riders
from app.models.order import OrderStatus
from app.models.restaurant import Restaurant
from app.models.self_delivery import (
    DeliveryPartner,
    DeliveryPing,
    DeliveryRun,
    RunStatus,
)

from .conftest import *  # noqa: F401,F403 — db, restaurant, menu, fixtures


@pytest.fixture(autouse=True)
def _sender(monkeypatch):
    """A configured sender by default, so a test about riders is about riders.

    Gate 3 is platform-wide and would otherwise appear as a problem in every
    case below, which is how a report trains somebody to skim past it.
    """
    monkeypatch.setattr(settings, "self_delivery_template", "nokvo_rider_v1")
    monkeypatch.setattr(settings, "platform_phone_number_id", "pn-platform")


@pytest.fixture(autouse=True)
def _one_session(db: AsyncSession, monkeypatch):
    """⚠️ THE TASK OPENS ITS OWN SESSION, AND THE TESTS RUN ON SQLITE.

    `_riders` is written for production, where `SessionLocal` reaches the same
    Postgres the app does. Here the data lives in the test's transaction, so the
    factory is pointed at it.

    ⚠️ PATCHED ON `app.core.db`, NOT ON `app.diagnose`. Every task in that file
    imports its dependencies INSIDE the function — deliberately, so a
    diagnostic cannot slow the app's import — which means the module attribute
    is re-read at call time and patching the diagnose module does nothing at
    all. It does not fail loudly either: the task quietly opens the real
    `DATABASE_URL`, which on a developer's laptop is a months-old sqlite file,
    and reports on that.
    """
    from contextlib import asynccontextmanager

    import app.core.db as core_db

    @asynccontextmanager
    async def _session():
        yield db

    monkeypatch.setattr(core_db, "SessionLocal", _session)


async def _run(capsys) -> tuple[int, str]:
    code = await _riders()
    return code, capsys.readouterr().out


# ------------------------------------------------------------------ the gates


async def test_a_kitchen_with_no_rider_is_named(capsys, db, self_delivering):
    """⚠️ THE QUIET FAILURE THIS WHOLE TASK IS FOR. `runs.offer` returns None
    when there is nobody to offer to — the order is cooked, nothing is written
    down, and the console shows no rider row because there is no run."""
    code, out = await _run(capsys)

    assert code == 1
    assert "has no active rider" in out
    assert "offered to nobody" in out


async def test_a_roster_of_deactivated_riders_is_no_roster(
    capsys, db, self_delivering, rider
):
    """`active` is what the offer path filters on, and a removed rider stays on
    the table. Counting rows rather than ACTIVE rows would report a kitchen as
    staffed by somebody who left last month."""
    rider.active = False
    await db.commit()

    code, out = await _run(capsys)

    assert code == 1
    assert "has no active rider" in out


async def test_a_staffed_kitchen_with_a_tracked_trip_is_clean(
    capsys, db, self_delivering, rider, make_order
):
    order = await make_order(status=OrderStatus.out_for_delivery)
    now = datetime.now(UTC)
    run = DeliveryRun(
        order_id=order.id,
        restaurant_id=self_delivering.id,
        partner_id=rider.id,
        status=RunStatus.delivered,
        expires_at=now + timedelta(hours=4),
        offered_at=now - timedelta(minutes=35),
        started_at=now - timedelta(minutes=30),
        delivered_at=now - timedelta(minutes=8),
    )
    db.add(run)
    await db.commit()
    db.add(DeliveryPing(run_id=run.id, lat=17.41, lng=78.43, accuracy_m=12.0))
    await db.commit()

    code, out = await _run(capsys)

    assert code == 0
    assert "Every gate is open" in out
    # The legs the capacity work will read, printed where a human can sanity
    # check them against one evening they remember.
    assert "wait 5m" in out
    assert "road 22m" in out


async def test_a_trip_nobody_was_tracked_on_is_the_headline(
    capsys, db, self_delivering, rider, make_order
):
    """⚠️ THE DINER'S MAP NEVER MOVED AND NOTHING ANYWHERE SAYS SO. The food
    arrives, the rider is fine, and the one surface that promised a live
    position quietly showed none."""
    order = await make_order(status=OrderStatus.out_for_delivery)
    now = datetime.now(UTC)
    db.add(
        DeliveryRun(
            order_id=order.id,
            restaurant_id=self_delivering.id,
            partner_id=rider.id,
            status=RunStatus.started,
            expires_at=now + timedelta(hours=4),
            offered_at=now - timedelta(minutes=12),
            started_at=now - timedelta(minutes=9),
        )
    )
    await db.commit()

    code, out = await _run(capsys)

    assert code == 1
    assert "NO POSITION EVER" in out
    assert "declining the location permission" in out


async def test_a_partly_tracked_history_is_reported_without_failing(
    capsys, db, self_delivering, rider, make_order
):
    """One rider who blocked location is a fact worth stating; it is not a
    broken platform, and calling it one is how a report gets ignored."""
    now = datetime.now(UTC)
    for index, pinged in enumerate((True, False)):
        order = await make_order(
            status=OrderStatus.out_for_delivery, code=f"NDTRK{index}"
        )
        run = DeliveryRun(
            order_id=order.id,
            restaurant_id=self_delivering.id,
            partner_id=rider.id,
            status=RunStatus.delivered,
            expires_at=now + timedelta(hours=4),
            offered_at=now - timedelta(minutes=40),
            started_at=now - timedelta(minutes=35),
            delivered_at=now - timedelta(minutes=10),
        )
        db.add(run)
        await db.commit()
        if pinged:
            db.add(DeliveryPing(run_id=run.id, lat=17.41, lng=78.43))
            await db.commit()

    code, out = await _run(capsys)

    assert code == 0
    assert "1 of 2 were never tracked" in out


async def test_no_run_has_ever_started(capsys, db, self_delivering, rider, make_order):
    """The link reached nobody, or nobody opened it. Distinguishable from "no
    runs at all", which means the order never even got to `ready`."""
    order = await make_order()
    now = datetime.now(UTC)
    db.add(
        DeliveryRun(
            order_id=order.id,
            restaurant_id=self_delivering.id,
            partner_id=rider.id,
            status=RunStatus.offered,
            expires_at=now + timedelta(hours=4),
            offered_at=now - timedelta(minutes=20),
        )
    )
    await db.commit()

    code, out = await _run(capsys)

    assert code == 1
    assert "no run has ever started" in out
    # And the live one is named, with whether the rider was ever messaged.
    assert "NOT SENT" in out


async def test_an_unset_template_is_a_named_cost_not_a_breakage(
    capsys, db, self_delivering, rider, make_order, monkeypatch
):
    """⚠️ IT IS THE STATE THIS PLATFORM IS ACTUALLY IN. No rider is messaged
    automatically, the console's "Send to rider" button carries every order, and
    that is a person's attention per order rather than an outage — so the report
    says exactly that instead of implying the kitchen cannot deliver."""
    monkeypatch.setattr(settings, "self_delivery_template", "")

    code, out = await _run(capsys)

    assert code == 1
    assert "SELF_DELIVERY_TEMPLATE   UNSET" in out
    assert "'Send to rider' button" in out


async def test_a_restaurant_left_on_courier_mode_is_stranded(
    capsys, db, restaurant: Restaurant, rider
):
    """README §145's window, reported rather than inferred: couriers are gone,
    so a restaurant with the switch off matches neither dispatch path and its
    orders are carried by nobody."""
    restaurant.self_delivery = False
    await db.commit()

    code, out = await _run(capsys)

    assert code == 1
    assert "COURIER MODE" in out
    assert "carried by nobody" in out


async def test_the_roster_count_is_per_restaurant(
    capsys, db, self_delivering, rider
):
    """Two kitchens, one rider between them. A platform-wide count would call
    the empty one staffed."""
    other = Restaurant(slug="other-kitchen", name="Other Kitchen", self_delivery=True)
    db.add(other)
    await db.commit()
    db.add(DeliveryPartner(restaurant_id=self_delivering.id, name="Sita", phone="919000000002"))
    await db.commit()

    code, out = await _run(capsys)

    assert code == 1
    assert "2 active rider(s)" in out
    assert "0 active rider(s)" in out
