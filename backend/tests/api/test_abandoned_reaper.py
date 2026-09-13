"""Abandoned restaurants, and the four conditions that must all hold to delete.

⚠️ THIS PASS EXISTS BECAUSE §124 REINTRODUCED A PROBLEM IT HAD TO REINTRODUCE.
Payment became a hard gate before Meta's popup, so the restaurant must exist
before there is anything to charge for — which means a rep who stops at the pay
step leaves a real row holding a UNIQUE, FROZEN SLUG. Without this sweep,
"deccan-dum-house" is taken forever by a restaurant that never existed, and the
second attempt 409s on a collision nobody can explain.

⚠️ AND IT DELETES, SO THE TESTS THAT MATTER ARE THE ONES WHERE IT MUST NOT.
Most of this file is about what survives.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.models import Restaurant, Subscription, SubscriptionStatus
from app.models.user import UserRole
from app.models.whatsapp import ConnectionStatus, WhatsAppAccount
from app.onboarding.reconciler import ABANDONED_AFTER, OnboardingReconciler
from tests.api.conftest import onboard_body, pay


@pytest.fixture
async def staff(client, make_user, sign_in, graph):
    sign_in(client, await make_user("rep", role=UserRole.superadmin))
    graph.happy()
    return client


async def _create(client, **over) -> int:
    body = onboard_body(**over)
    for key in ("code", "waba_id", "phone_number_id"):
        body.pop(key, None)
    response = await client.post("/api/admin/restaurants", json=body)
    assert response.status_code == 201, response.text
    return response.json()["restaurant"]["id"]


async def _age(db, restaurant_id: int, *, by: timedelta) -> None:
    """Backdate a restaurant so the cutoff has passed."""
    restaurant = await db.get(Restaurant, restaurant_id)
    restaurant.created_at = datetime.now(UTC) - by
    await db.commit()


async def _reap(db, sessions) -> int:
    runner = OnboardingReconciler(sessions)
    return await runner._reap_abandoned(db)


async def _alive(db) -> list[int]:
    return [r.id for r in (await db.scalars(select(Restaurant))).all()]


# ------------------------------------------------------------------- it reaps


async def test_an_unpaid_unconnected_restaurant_is_reaped(staff, db, sessions):
    rid = await _create(staff)
    await _age(db, rid, by=ABANDONED_AFTER + timedelta(hours=1))

    assert await _reap(db, sessions) == 1
    assert await _alive(db) == []


async def test_the_slug_is_free_again_afterwards(staff, db, sessions):
    """⚠️ THE WHOLE POINT. `restaurants.slug` is unique and frozen after
    creation, so a squatted slug is permanent until the row goes."""
    rid = await _create(staff, restaurant={"name": "Deccan Dum House"})
    await _age(db, rid, by=ABANDONED_AFTER + timedelta(hours=1))
    await _reap(db, sessions)

    again = await _create(staff, restaurant={"name": "Deccan Dum House"})

    restaurant = await db.get(Restaurant, again)
    assert restaurant.slug == "deccan-dum-house"


# ------------------------------------------------------ and everything it must not


async def test_a_fresh_restaurant_is_left_alone(staff, db, sessions):
    """⚠️ LONG ENOUGH TO SURVIVE A LUNCH BREAK AND A FAILED CARD. A rep whose
    owner went to fetch a different card must not come back to find the
    restaurant gone and the slug still taken."""
    await _create(staff)

    assert await _reap(db, sessions) == 0
    assert len(await _alive(db)) == 1


async def test_a_restaurant_just_inside_the_window_is_left_alone(
    staff, db, sessions
):
    rid = await _create(staff)
    await _age(db, rid, by=ABANDONED_AFTER - timedelta(hours=1))

    assert await _reap(db, sessions) == 0


async def test_a_restaurant_that_paid_is_never_reaped(staff, db, sessions):
    """⚠️ DELETING SOMETHING SOMEBODY PAID FOR IS NOT A CLEANUP. A restaurant
    that paid and then stalled at Meta is a support conversation."""
    rid = await _create(staff)
    await pay(db, rid)
    await _age(db, rid, by=ABANDONED_AFTER * 10)

    assert await _reap(db, sessions) == 0
    assert await _alive(db) == [rid]


async def test_a_connected_restaurant_is_never_reaped(staff, db, sessions):
    """Whatever its billing says. §71.6 — a payment problem is not a reason to
    destroy a working connection."""
    rid = await _create(staff)
    db.add(
        WhatsAppAccount(
            restaurant_id=rid,
            provider="meta_cloud",
            status=ConnectionStatus.live,
        )
    )
    await db.commit()
    await _age(db, rid, by=ABANDONED_AFTER * 10)

    assert await _reap(db, sessions) == 0
    assert await _alive(db) == [rid]


async def test_a_trading_restaurant_is_never_reaped(staff, db, sessions):
    rid = await _create(staff)
    restaurant = await db.get(Restaurant, rid)
    restaurant.accepts_orders = True
    await db.commit()
    await _age(db, rid, by=ABANDONED_AFTER * 10)

    assert await _reap(db, sessions) == 0


async def test_a_restaurant_with_one_collected_charge_survives_a_cancellation(
    staff, db, sessions
):
    """It paid once. That it later cancelled does not make the row litter."""
    rid = await _create(staff)
    await pay(db, rid)
    sub = await db.scalar(
        select(Subscription).where(Subscription.restaurant_id == rid)
    )
    sub.status = SubscriptionStatus.cancelled
    await db.commit()
    await _age(db, rid, by=ABANDONED_AFTER * 10)

    assert await _reap(db, sessions) == 0


async def test_only_the_abandoned_one_goes(staff, db, sessions):
    """The sweep is a filter, not a truncate."""
    kept = await _create(staff, restaurant={"name": "Paid Place"})
    await pay(db, kept)
    doomed = await _create(staff, restaurant={"name": "Abandoned Place"})
    await _age(db, kept, by=ABANDONED_AFTER * 10)
    await _age(db, doomed, by=ABANDONED_AFTER * 10)

    assert await _reap(db, sessions) == 1
    assert await _alive(db) == [kept]
