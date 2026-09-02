"""What a signed Razorpay event does to a subscription — and what it must not.

⚠️ THE PROPERTY THIS FILE PROTECTS IS THAT A KITCHEN KEEPS WORKING. A charge
fails for reasons that have nothing to do with willingness to pay — a bank
outage, a daily limit, a mandate that lapsed when a card was reissued. A
restaurant discovering mid-dinner that its bot has stopped answering diners is a
far worse outcome than a week of unpaid service, and it is the DINERS who notice
first.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.billing import service, subscriptions as api
from app.models import Subscription, SubscriptionStatus

pytestmark = pytest.mark.asyncio


async def _subscription(db, restaurant, **over):
    row = Subscription(
        restaurant_id=restaurant.id,
        plan_code=over.pop("plan_code", "growth_12"),
        term_months=over.pop("term_months", 12),
        status=over.pop("status", SubscriptionStatus.pending_mandate),
        razorpay_subscription_id="sub_live_1",
        **over,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


def _event(name: str, **entity) -> dict:
    return {
        "event": name,
        "payload": {"subscription": {"entity": {"id": "sub_live_1", **entity}}},
    }


# ------------------------------------------------------------------ charges


async def test_a_charge_activates_and_counts(db, restaurant):
    row = await _subscription(db, restaurant)

    await service.apply_event(
        db, api.CHARGED, _event(api.CHARGED, amount=750_000)["payload"]
        ["subscription"]["entity"]
    )

    await db.refresh(row)
    assert row.status is SubscriptionStatus.active
    assert row.charges_collected == 1
    assert row.last_charge_paise == 750_000
    assert row.last_charge_at is not None


async def test_charges_accumulate(db, restaurant):
    row = await _subscription(db, restaurant)

    for _ in range(3):
        await service.apply_event(
            db, api.CHARGED, {"id": "sub_live_1", "amount": 750_000}
        )

    await db.refresh(row)
    assert row.charges_collected == 3


async def test_a_success_clears_the_behind_marker(db, restaurant):
    """`past_due_since` must mean "currently behind", not "was ever behind"."""
    row = await _subscription(db, restaurant, status=SubscriptionStatus.active)
    await service.apply_event(db, api.PENDING, {"id": "sub_live_1"})
    await db.refresh(row)
    assert row.past_due_since is not None

    await service.apply_event(db, api.CHARGED, {"id": "sub_live_1", "amount": 1})

    await db.refresh(row)
    assert row.past_due_since is None


# --------------------------------------------------------------- the failure


async def test_a_failed_charge_marks_past_due_and_keeps_serving(db, restaurant):
    """⚠️ THE ONE THAT MATTERS. `past_due` is a warning, not a shutdown."""
    row = await _subscription(db, restaurant, status=SubscriptionStatus.active)

    await service.apply_event(db, api.PENDING, {"id": "sub_live_1"})

    await db.refresh(row)
    assert row.status is SubscriptionStatus.past_due
    assert row.serving is True, "a failed charge must not stop the kitchen"
    assert row.past_due_since is not None


async def test_pending_mandate_is_also_serving(db, restaurant):
    """UPI Autopay is approved on the owner's phone later; blocking go-live on
    it would strand a working kitchen."""
    row = await _subscription(db, restaurant)

    assert row.status is SubscriptionStatus.pending_mandate
    assert row.serving is True


async def test_halted_is_not_serving(db, restaurant):
    """Razorpay giving up after repeated failures IS an end."""
    row = await _subscription(db, restaurant, status=SubscriptionStatus.active)

    await service.apply_event(db, api.HALTED, {"id": "sub_live_1"})

    await db.refresh(row)
    assert row.status is SubscriptionStatus.halted
    assert row.serving is False


# ---------------------------------------------------------------- the edges


async def test_a_late_charge_does_not_revive_a_cancelled_plan(db, restaurant):
    """⚠️ EVENTS ARRIVE OUT OF ORDER. A stale success after a cancellation must
    not put a restaurant back on a plan somebody ended."""
    row = await _subscription(db, restaurant, status=SubscriptionStatus.active)
    await service.apply_event(db, api.CANCELLED, {"id": "sub_live_1"})
    await db.refresh(row)
    assert row.status is SubscriptionStatus.cancelled

    await service.apply_event(db, api.CHARGED, {"id": "sub_live_1", "amount": 1})

    await db.refresh(row)
    assert row.status is SubscriptionStatus.cancelled


async def test_an_unknown_subscription_is_ignored_not_failed(db, restaurant):
    """⚠️ RETURNING AN ERROR WOULD MAKE RAZORPAY RETRY FOREVER over a
    subscription belonging to the other environment sharing this endpoint."""
    await _subscription(db, restaurant)

    result = await service.apply_event(
        db, api.CHARGED, {"id": "sub_from_another_account", "amount": 1}
    )

    assert result is None


async def test_an_unhandled_event_is_not_delivered(db):
    """Reacting to an event nobody has reasoned about is how a working kitchen
    gets switched off by a notification."""
    assert api.read_event({"event": "payment.captured"}) is None
    assert api.read_event({"event": "subscription.updated"}) is None


async def test_an_event_with_no_entity_is_refused(db):
    assert api.read_event({"event": api.CHARGED, "payload": {}}) is None
    assert (
        api.read_event(
            {"event": api.CHARGED, "payload": {"subscription": {"entity": {}}}}
        )
        is None
    )


async def test_a_handled_event_is_delivered(db):
    parsed = api.read_event(_event(api.CHARGED, amount=5))
    assert parsed is not None
    event, entity = parsed
    assert event == api.CHARGED
    assert entity["id"] == "sub_live_1"


# ---------------------------------------------------------------- priority


async def test_priority_needs_an_active_mandate(db, restaurant):
    """⚠️ OTHERWISE "CHOOSE THE PLAN, NEVER APPROVE THE MANDATE" IS FREE
    RANKING."""
    row = await _subscription(db, restaurant, plan_code="growth_12")

    assert row.has_priority is False

    await service.apply_event(db, api.CHARGED, {"id": "sub_live_1", "amount": 1})
    await db.refresh(row)

    assert row.has_priority is True


async def test_a_plan_without_priority_never_has_it(db, restaurant):
    row = await _subscription(
        db, restaurant, plan_code="marketing_3", status=SubscriptionStatus.active
    )

    assert row.has_priority is False
