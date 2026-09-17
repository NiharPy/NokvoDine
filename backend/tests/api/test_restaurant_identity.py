"""The two numbers that identify a business, and the pair that checks itself.

⚠️ THE DOCUMENT AND THE NUMBER ARE DIFFERENT THINGS, and collecting only the
first was the gap this closes. `DocumentKind.business_pan` has been compulsory
since the onboarding gate existed, so every restaurant has the card in private
storage — and nothing could query it, match it against a GSTIN, or put it on a
document, because a scan is not a number. `Restaurant.business_pan` existed as a
column the whole time with nothing on the platform writing to it.

The tests below are mostly about the CROSS-CHECK. A GSTIN carries its holder's
PAN at characters 3-12, so a restaurant that supplies both has handed over the
same ten characters twice — and that is the only real verification either number
gets, on a pair that both end up on a tax invoice.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.models import Restaurant, UserRole
from tests.api.conftest import onboard, onboard_body, pay

pytestmark = pytest.mark.asyncio

#: A real-shaped GSTIN with a correct check digit, and the PAN it embeds.
GSTIN = "27AAPFU0939F1ZV"
PAN = "AAPFU0939F"


@pytest.fixture
async def staff(client, make_user, sign_in):
    user = await make_user("rep", role=UserRole.superadmin)
    sign_in(client, user)
    return client, user


@pytest.fixture(autouse=True)
def _meta_says_yes(graph):
    """Every leg of the Embedded Signup succeeding, so any refusal below is
    one this code made rather than one Meta made."""
    graph.happy()
    return graph


async def _onboard(client, db, **restaurant):
    body = onboard_body()
    body["restaurant"].update(restaurant)
    return await onboard(client, db, **body)


async def _only(db) -> Restaurant:
    return (await db.execute(select(Restaurant))).scalars().one()


# ------------------------------------------------------------------- the write


async def test_the_pan_is_stored_at_onboarding(staff, db):
    """The column stops being dead."""
    client, _ = staff
    response = await _onboard(client, db, business_pan=PAN)

    assert response.status_code == 201, response.text
    assert (await _only(db)).business_pan == PAN


async def test_the_pan_is_upper_cased(staff, db):
    """A rep typing off a laminated card in lower case has not made a mistake."""
    client, _ = staff
    assert (await _onboard(client, db, business_pan=PAN.lower())).status_code == 201
    assert (await _only(db)).business_pan == PAN


async def test_the_pan_is_returned_to_the_console(staff, db):
    client, _ = staff
    response = await _onboard(client, db, business_pan=PAN)
    assert response.json()["restaurant"]["business_pan"] == PAN


async def test_a_restaurant_without_a_pan_still_onboards(staff, db):
    """⚠️ THE COLUMN IS NULLABLE AND MUST STAY REACHABLE WITHOUT IT.

    Every restaurant onboarded before this field existed has none. The
    compulsory thing has always been the DOCUMENT — enforced by the gate in
    `test_onboarding_gate.py` — and making the number compulsory too would
    refuse a visit over a card that is already in the bucket.
    """
    client, _ = staff
    assert (await _onboard(client, db)).status_code == 201
    assert (await _only(db)).business_pan is None


# ------------------------------------------------------------- the cross-check


async def test_a_pan_that_matches_its_gstin_is_accepted(staff, db):
    client, _ = staff
    assert (
        await _onboard(client, db, business_pan=PAN, gstin=GSTIN)
    ).status_code == 201

    restaurant = await _only(db)
    assert (restaurant.business_pan, restaurant.gstin) == (PAN, GSTIN)


async def test_a_pan_that_contradicts_its_gstin_creates_nothing(staff, db):
    """⚠️ THE ONE THAT EARNS THE FEATURE.

    Two numbers read off two cards onto one screen, and a mistyped character in
    either would otherwise reach a filed document. Refused, and — because this
    is a cheap refusal that happens before Meta is called — no restaurant is
    created and no single-use code is spent.
    """
    client, _ = staff
    response = await _onboard(client, db, business_pan="AAACA0000A", gstin=GSTIN)

    assert response.status_code == 422
    assert "disagree" in response.text
    assert (await db.execute(select(Restaurant))).scalars().all() == []


async def test_the_refusal_happens_before_meta_is_called(staff, graph, db):
    """A single-use code must not be spent on something answerable offline."""
    client, _ = staff
    await _onboard(client, db, business_pan="AAACA0000A", gstin=GSTIN)
    assert graph.requests == [], (
        "Meta was called before the payload was checked; the owner's "
        "single-use code would have been spent on a refusal."
    )


async def test_a_malformed_pan_is_refused(staff, db):
    client, _ = staff
    response = await _onboard(client, db, business_pan="AAACA000")
    assert response.status_code == 422
    assert "10 characters" in response.text


async def test_either_number_alone_is_fine(staff, db):
    """The cross-check is about a PAIR. One number cannot contradict a number
    that was never given."""
    client, _ = staff
    assert (await _onboard(client, db, gstin=GSTIN)).status_code == 201
    restaurant = await _only(db)
    assert restaurant.gstin == GSTIN and restaurant.business_pan is None


# ------------------------------------------------------------------- on update


async def test_the_pan_can_be_corrected_afterwards(staff, db):
    client, _ = staff
    created = await _onboard(client, db, business_pan=PAN)
    restaurant_id = created.json()["restaurant"]["id"]

    response = await client.patch(
        f"/api/admin/restaurants/{restaurant_id}",
        json={"business_pan": "AAACA0000A"},
    )
    assert response.status_code == 200
    await db.refresh(await _only(db))
    assert (await _only(db)).business_pan == "AAACA0000A"


async def test_a_contradicting_pair_is_refused_on_update_too(staff, db):
    client, _ = staff
    created = await _onboard(client, db)
    restaurant_id = created.json()["restaurant"]["id"]

    response = await client.patch(
        f"/api/admin/restaurants/{restaurant_id}",
        json={"business_pan": "AAACA0000A", "gstin": GSTIN},
    )
    assert response.status_code == 422
    assert "disagree" in response.text


# ------------------------------------------------------- the delivery decision
#
# ⚠️ BOTH OF THESE BECAME REACHABLE AT CREATION ONLY WHEN THE ONBOARDING WIZARD
# STARTED ASKING THE DELIVERY QUESTION. Until then `self_delivery` could arrive
# solely through a PATCH — where its rule already lived — and `flat_delivery_fee`
# was on the model, documented in README §51, and exposed by no schema at all,
# so the subsidy it describes could not be turned on by any caller.


async def test_a_flat_delivery_fee_can_be_agreed_at_onboarding(staff, db):
    """The restaurant absorbs the gap to the courier's real quote. Recorded as
    the deliberate choice it is rather than left at the column's default."""
    client, _ = staff
    assert (await _onboard(client, db, flat_delivery_fee=True)).status_code == 201
    assert (await _only(db)).flat_delivery_fee is True


async def test_the_default_is_still_the_metered_fee(staff, db):
    """A rep who says nothing must not accidentally commit a kitchen to a
    subsidy. §51's rule is that the diner pays what the courier quoted."""
    client, _ = staff
    assert (await _onboard(client, db)).status_code == 201
    assert (await _only(db)).flat_delivery_fee is False


async def test_self_delivery_at_onboarding_seeds_the_fee_it_was_not_given(staff, db):
    """⚠️ THIS ASSERTED A 422 UNTIL README §145, AND THE RULE MOVED RATHER THAN
    RELAXED.

    NULL means "never configured" and is what makes the console stop asking, so
    a row created with the fee NULL is a kitchen delivering for an amount nobody
    ever agreed. That still must not happen — but refusing is no longer the way
    to stop it, because `self_delivery` now defaults ON and every caller that
    omits a rider fee would be refused for a field it has no opinion about.

    So the column is seeded from `delivery_fee_paise`, exactly as
    `update_restaurant` and migration `c81f4a27e6d3` do it. The wizard still
    makes a human answer (`onboarding/draft.ts`), which is where a deliberate
    choice belongs.
    """
    client, _ = staff
    response = await _onboard(client, db, delivery_fee_paise=2_900)

    assert response.status_code == 201, response.text
    restaurant = await _only(db)
    assert restaurant.self_delivery is True
    assert restaurant.self_delivery_fee_paise == 2_900


async def test_couriers_cannot_be_asked_for_at_onboarding(staff, db):
    """The one refusal this route still has. A restaurant created with the
    switch off matches neither dispatch path — README §145."""
    client, _ = staff
    response = await _onboard(client, db, self_delivery=False)

    assert response.status_code == 422
    assert "no delivery partners" in response.text
    assert (await db.execute(select(Restaurant))).scalars().all() == []


async def test_self_delivery_with_a_fee_in_the_same_call_works(staff, db):
    client, _ = staff
    response = await _onboard(
        client, db, self_delivery=True, self_delivery_fee_paise=2000
    )

    assert response.status_code == 201
    restaurant = await _only(db)
    assert restaurant.self_delivery is True
    assert restaurant.self_delivery_fee_paise == 2000


async def test_free_self_delivery_is_a_real_answer(staff, db):
    """0 is a choice, not an absence — the distinction the nullable column
    exists to hold."""
    client, _ = staff
    response = await _onboard(
        client, db, self_delivery=True, self_delivery_fee_paise=0
    )

    assert response.status_code == 201
    assert (await _only(db)).self_delivery_fee_paise == 0


async def test_the_self_delivery_refusal_happens_before_meta_is_called(staff, graph, db):
    """⚠️ THE TRIGGER CHANGED WITH §145, THE GUARANTEE DID NOT. This used to
    send `self_delivery=True` with no fee, which is now seeded rather than
    refused; `self_delivery=False` is the refusal this route still has, and the
    ordering it proves is the valuable part — a payload that is going to be
    rejected must not spend the owner's single-use Meta code first."""
    client, _ = staff
    await _onboard(client, db, self_delivery=False)
    assert graph.requests == [], (
        "Meta was called before the payload was checked; the owner's "
        "single-use code would have been spent on a refusal."
    )
