"""`/api/pricing` — the switch that moves NOKVO's fee between diner and kitchen.

The fee AMOUNT is deliberately not writable here, and
`test_the_fee_amount_cannot_be_set_by_a_restaurant` is the test that matters:
`SERVICE_CHARGE_PAISE` is a term in a signed agreement, and a route that
accepted it would let a restaurant choose what NOKVO earns.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.cart.service import SERVICE_CHARGE_PAISE
from app.models import Restaurant, UserRole
from app.models.audit import AdminAuditEvent


@pytest.fixture
async def owner(client, restaurant, make_user, sign_in):
    sign_in(client, await make_user("owner", role=UserRole.owner, restaurant=restaurant))
    return restaurant


async def test_a_new_restaurant_passes_the_fee_on(client, owner):
    """⚠️ THE DEFAULT IS THE CURRENT BEHAVIOUR, AND A DEFAULT OF TRUE WOULD BE A
    PRICE CUT NOBODY AGREED TO — ₹7.50 an order moved off every diner's bill
    and onto every restaurant's, platform-wide, at deploy."""
    body = (await client.get("/api/pricing")).json()
    assert body["fee_borne_by_restaurant"] is False
    assert body["platform_fee_paise"] == SERVICE_CHARGE_PAISE


async def test_the_switch_moves_both_ways(client, owner):
    on = await client.patch("/api/pricing", json={"fee_borne_by_restaurant": True})
    assert on.status_code == 200
    assert on.json()["fee_borne_by_restaurant"] is True

    off = await client.patch("/api/pricing", json={"fee_borne_by_restaurant": False})
    assert off.json()["fee_borne_by_restaurant"] is False


async def test_the_fee_amount_cannot_be_set_by_a_restaurant(client, db, owner):
    """⚠️ A KITCHEN MUST NOT BE ABLE TO PRICE NOKVO'S OWN FEE.

    Pydantic ignores unknown keys by default, so this does not 422 — it is
    accepted and the figure is untouched, which is the behaviour worth pinning.
    A field added to `PricingIn` tomorrow would break this test, which is the
    point.
    """
    body = (
        await client.patch(
            "/api/pricing",
            json={"fee_borne_by_restaurant": True, "platform_fee_paise": 1},
        )
    ).json()
    assert body["platform_fee_paise"] == SERVICE_CHARGE_PAISE


async def test_the_change_is_audited_with_both_sides(client, db, owner):
    """"Who moved ₹7.50 an order, and when" has exactly one place to look."""
    await client.patch("/api/pricing", json={"fee_borne_by_restaurant": True})

    events = (
        await db.execute(
            select(AdminAuditEvent).where(
                AdminAuditEvent.action == "restaurant.fee_bearer_changed"
            )
        )
    ).scalars().all()
    assert len(events) == 1
    assert events[0].detail["fee_borne_by_restaurant"] == {"from": False, "to": True}


async def test_setting_the_value_it_already_has_writes_no_audit_row(
    client, db, owner
):
    """Nothing happened, so the log says nothing — a console that re-saves a
    form should not manufacture history."""
    await client.patch("/api/pricing", json={"fee_borne_by_restaurant": False})

    count = (
        await db.execute(
            select(AdminAuditEvent).where(
                AdminAuditEvent.action == "restaurant.fee_bearer_changed"
            )
        )
    ).scalars().all()
    assert count == []


async def test_another_tenant_cannot_read_or_move_this_kitchens_fee(
    client, db, owner, make_user, sign_in
):
    """Scoped from the session, never from a body — the rule
    `tests/api/test_route_authz.py` enforces on the assembled app. The intruder
    gets their OWN row, not a 404, because `/api/pricing` takes no id at all:
    there is nothing in the request for them to point at somebody else."""
    await client.patch("/api/pricing", json={"fee_borne_by_restaurant": True})

    other = Restaurant(slug="other", name="Other Kitchen", owner_phone="919000000002")
    db.add(other)
    await db.commit()
    await db.refresh(other)
    sign_in(client, await make_user("intruder", role=UserRole.owner, restaurant=other))

    assert (await client.get("/api/pricing")).json()["fee_borne_by_restaurant"] is False
    await client.patch("/api/pricing", json={"fee_borne_by_restaurant": False})

    # And the victim's choice stands.
    await db.refresh(owner)
    assert owner.fee_borne_by_restaurant is True
