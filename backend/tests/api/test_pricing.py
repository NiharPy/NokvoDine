"""`/api/pricing` — the switch that moves NOKVO's fee between diner and kitchen.

The fee AMOUNTS are deliberately not writable here, and
`test_the_fee_amounts_cannot_be_set_by_a_restaurant` is the test that matters:
both are terms in a signed agreement, and a route that accepted either would
let a restaurant choose what NOKVO earns.

⚠️ **AND THERE ARE TWO AMOUNTS SINCE §187**, one per fulfilment mode. The route
returns both and the console prints both; a response carrying only the delivery
figure is one an owner reads as the price of every order they take.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.cart.service import (
    DELIVERY_PLATFORM_FEE_PAISE,
    TAKEAWAY_PLATFORM_FEE_PAISE,
)
from app.models import Restaurant, UserRole
from app.models.audit import AdminAuditEvent


@pytest.fixture
async def owner(client, restaurant, make_user, sign_in):
    sign_in(client, await make_user("owner", role=UserRole.owner, restaurant=restaurant))
    return restaurant


async def test_a_new_restaurant_passes_the_fee_on(client, owner):
    """⚠️ THE DEFAULT IS THE CURRENT BEHAVIOUR, AND A DEFAULT OF TRUE WOULD BE A
    PRICE CUT NOBODY AGREED TO — the fee on every order moved off every diner's
    bill and onto every restaurant's, platform-wide, at deploy."""
    body = (await client.get("/api/pricing")).json()
    assert body["fee_borne_by_restaurant"] is False
    assert body["delivery_platform_fee_paise"] == DELIVERY_PLATFORM_FEE_PAISE
    assert body["takeaway_platform_fee_paise"] == TAKEAWAY_PLATFORM_FEE_PAISE


async def test_both_fees_are_quoted_and_the_collection_is_the_cheaper_one(
    client, owner
):
    """⚠️ **THE CONSOLE CANNOT PRINT WHAT THE ROUTE DOES NOT SEND.** `FeeCard`
    states each option as what it costs, and until §187 one figure covered every
    order. A response that still carried one would leave the card quoting ₹7.50
    on collections — a number no diner is charged and no kitchen is docked.

    The ordering is asserted rather than the two literals alone: a collection
    costing MORE than a delivery is the direction that would mean somebody had
    swapped the constants, which is the one mistake here that looks correct.
    """
    body = (await client.get("/api/pricing")).json()

    assert body["delivery_platform_fee_paise"] == 750
    assert body["takeaway_platform_fee_paise"] == 500
    assert body["takeaway_platform_fee_paise"] < body["delivery_platform_fee_paise"]


async def test_the_switch_moves_both_ways(client, owner):
    on = await client.patch("/api/pricing", json={"fee_borne_by_restaurant": True})
    assert on.status_code == 200
    assert on.json()["fee_borne_by_restaurant"] is True

    off = await client.patch("/api/pricing", json={"fee_borne_by_restaurant": False})
    assert off.json()["fee_borne_by_restaurant"] is False


async def test_the_fee_amounts_cannot_be_set_by_a_restaurant(client, db, owner):
    """⚠️ A KITCHEN MUST NOT BE ABLE TO PRICE NOKVO'S OWN FEE.

    Pydantic ignores unknown keys by default, so this does not 422 — it is
    accepted and the figures are untouched, which is the behaviour worth
    pinning. A field added to `PricingIn` tomorrow would break this test, which
    is the point.

    Both names are sent, including the old single `platform_fee_paise`: a
    restaurant reaching for the figure it read in last month's response must not
    find it writable under either spelling.
    """
    body = (
        await client.patch(
            "/api/pricing",
            json={
                "fee_borne_by_restaurant": True,
                "platform_fee_paise": 1,
                "delivery_platform_fee_paise": 1,
                "takeaway_platform_fee_paise": 1,
            },
        )
    ).json()
    assert body["delivery_platform_fee_paise"] == DELIVERY_PLATFORM_FEE_PAISE
    assert body["takeaway_platform_fee_paise"] == TAKEAWAY_PLATFORM_FEE_PAISE


async def test_the_change_is_audited_with_both_sides(client, db, owner):
    """"Who moved the fee, and when" has exactly one place to look."""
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
    # ⚠️ **AND WHAT THE FEES WERE AT THE TIME**, both of them. The row is read
    # by somebody reconstructing a payout dispute months later, and a figure
    # that has since changed makes the rest of the row unreadable.
    assert events[0].detail["delivery_platform_fee_paise"] == DELIVERY_PLATFORM_FEE_PAISE
    assert events[0].detail["takeaway_platform_fee_paise"] == TAKEAWAY_PLATFORM_FEE_PAISE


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


# ------------------------------------------------- dine-in is not a choice (§220)


async def test_the_dine_in_fee_is_quoted_so_the_card_can_name_it(client, owner):
    """⚠️ **THE SWITCH DOES NOT APPLY TO DINE-IN, AND `FeeCard` COULD NOT SAY SO.**

    `app/cart/service.py` forces `borne = True` on a dine-in round — "on dine-in
    there is no choice, which is a commercial term and not a bug". The card
    named only delivery and collection, so an owner who chose "add it to the
    diner's bill" was still paying the dine-in fee out of their payout with
    nothing on screen mentioning dine-in at all.

    ⚠️ AND THE THRESHOLD TRAVELS TOO, for the reason this module already gives
    about the fee figures: a number hard-coded in the console is one that
    disagrees with the backend the day it moves.
    """
    from app.cart.service import DINE_IN_FEE_FROM_PAISE, DINE_IN_PLATFORM_FEE_PAISE

    body = (await client.get("/api/pricing")).json()

    assert body["dine_in_platform_fee_paise"] == DINE_IN_PLATFORM_FEE_PAISE
    assert body["dine_in_fee_from_paise"] == DINE_IN_FEE_FROM_PAISE


async def test_a_kitchen_with_no_tables_is_told_so_and_says_nothing(
    client, db, owner
):
    """⚠️ **SO THE CARD CAN STAY SILENT.** A paragraph about losing a choice you
    never had, for a service you do not offer, is worse than no paragraph — and
    it crowds out the two that do apply.
    """
    # ⚠️ STATED, NOT INHERITED. Dine-in defaults ON since §227 — every
    # restaurant gets every feature — so a test about the kitchen that does NOT
    # offer it has to turn it off rather than take the column default for
    # granted. What the card does with each answer is what this is about.
    owner.dine_in_enabled = False
    await db.commit()

    assert (await client.get("/api/pricing")).json()["dine_in_enabled"] is False

    owner.dine_in_enabled = True
    await db.commit()

    assert (await client.get("/api/pricing")).json()["dine_in_enabled"] is True


async def test_moving_the_switch_does_not_move_the_dine_in_fee(client, owner):
    """The one thing this route CAN change must not appear to change the one it
    cannot. Whichever way the switch goes, the dine-in figure is the same — it
    is a commercial term, not a setting."""
    from app.cart.service import DINE_IN_PLATFORM_FEE_PAISE

    on = await client.patch("/api/pricing", json={"fee_borne_by_restaurant": True})
    off = await client.patch("/api/pricing", json={"fee_borne_by_restaurant": False})

    assert on.json()["dine_in_platform_fee_paise"] == DINE_IN_PLATFORM_FEE_PAISE
    assert off.json()["dine_in_platform_fee_paise"] == DINE_IN_PLATFORM_FEE_PAISE
