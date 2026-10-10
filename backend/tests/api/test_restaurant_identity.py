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


async def test_a_restaurant_cannot_onboard_without_a_pan(staff, db):
    """⚠️ THIS REVERSES A DELIBERATE EARLIER DECISION, AND THE REASONING THEN
    WAS NOT WRONG — IT WAS ANSWERING A DIFFERENT QUESTION.

    The test here used to assert the opposite, on the grounds that the
    compulsory thing had always been the PAN *document* and refusing a visit
    over a number, when the card was already in the bucket, helped nobody.

    What changed is what the number is FOR. It is not filing; it is the
    identity a settlement account is registered against, and a restaurant
    onboarded without one cannot be paid past a threshold nobody discovers
    until money is owed. A refusal at the form is cheap. A restaurant that has
    been trading for a month and cannot be settled is not.

    ⚠️ ON CREATE ONLY. `RestaurantUpdate` is untouched, so the back catalogue
    that has no PAN stays editable — see `_tax_identity_is_complete`.
    """
    client, _ = staff
    refused = await _onboard(client, db, business_pan=None)
    assert refused.status_code == 422
    assert "PAN" in refused.text


async def test_turnover_above_the_threshold_requires_a_gstin(staff, db):
    """A restaurant registered for GST must invoice under it.

    ⚠️ THE DECLARATION IS ASKED, NOT COMPUTED. NOKVO cannot see a restaurant's
    books, and the threshold is ₹20 lakh for services but ₹10 lakh in the
    special category states — so a number NOKVO derived would be a guess
    dressed as a fact. What can be held is the answer somebody gave.
    """
    client, _ = staff
    refused = await _onboard(
        client, db, turnover_above_threshold=True, gstin=None
    )
    assert refused.status_code == 422
    assert "GSTIN" in refused.text


async def test_below_the_threshold_a_gstin_is_not_required(staff, db):
    client, _ = staff
    created = await _onboard(client, db, turnover_above_threshold=False, gstin=None)
    assert created.status_code == 201
    assert (await _only(db)).gstin is None


async def test_the_declaration_itself_cannot_be_skipped(staff, db):
    """Silence is not "below the threshold". It is an unanswered question, and
    answering it for somebody is how a restaurant ends up trading without a
    GSTIN it was legally required to hold."""
    client, _ = staff
    refused = await _onboard(client, db, turnover_above_threshold=None)
    assert refused.status_code == 422
    assert "turnover" in refused.text.lower()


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


async def test_a_gstin_without_a_pan_is_now_refused(staff, db):
    """⚠️ THIS ALSO REVERSES, AND FOR THE SAME REASON AS THE PAN RULE ABOVE.

    It used to read "either number alone is fine", because the cross-check is
    about a PAIR and one number cannot contradict a number that was never
    given. That is still true of the cross-check — and no longer decides the
    outcome, because the PAN is now required on its own account.
    """
    client, _ = staff
    refused = await _onboard(client, db, gstin=GSTIN, business_pan=None)
    assert refused.status_code == 422
    assert "PAN" in refused.text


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


async def test_onboarding_without_a_rate_leaves_it_unset(staff, db):
    """⚠️ A 422 UNTIL §145, A SEED UNTIL §146, AND NEITHER NOW.

    §145 seeded the column from `delivery_fee_paise` so that a caller omitting
    a rider fee was not refused over a field it has no opinion about. §146 made
    the column a rate per KILOMETRE, and the same copy would have written ₹10/km
    — the maximum — onto every restaurant advertising ₹10 or more.

    NULL is therefore left alone. It charges nobody
    (`app/delivery/pricing.py`), and the wizard makes a human answer
    (`onboarding/draft.ts`), which is where a deliberate choice belongs.
    """
    client, _ = staff
    response = await _onboard(client, db, delivery_fee_paise=2_900)

    assert response.status_code == 201, response.text
    restaurant = await _only(db)
    assert restaurant.self_delivery is True
    assert restaurant.self_delivery_per_km_paise is None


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
        client, db, self_delivery=True, self_delivery_per_km_paise=900
    )

    assert response.status_code == 201
    restaurant = await _only(db)
    assert restaurant.self_delivery is True
    assert restaurant.self_delivery_per_km_paise == 900


async def test_free_self_delivery_is_a_real_answer(staff, db):
    """0 is a choice, not an absence — the distinction the nullable column
    exists to hold."""
    client, _ = staff
    response = await _onboard(
        client, db, self_delivery=True, self_delivery_per_km_paise=0
    )

    assert response.status_code == 201
    assert (await _only(db)).self_delivery_per_km_paise == 0


async def test_the_self_delivery_refusal_happens_before_meta_is_called(staff, graph, db):
    """⚠️ THE TRIGGER CHANGED WITH §145, THE GUARANTEE DID NOT. This used to
    send `self_delivery=True` with no fee, which is no longer refused at all —
    the column is simply left NULL (§146); `self_delivery=False` is the refusal this route still has, and the
    ordering it proves is the valuable part — a payload that is going to be
    rejected must not spend the owner's single-use Meta code first."""
    client, _ = staff
    await _onboard(client, db, self_delivery=False)
    assert graph.requests == [], (
        "Meta was called before the payload was checked; the owner's "
        "single-use code would have been spent on a refusal."
    )


# ------------------------------------------------- the number that is the door


async def test_a_restaurant_cannot_onboard_without_the_owners_number(staff, db):
    """⚠️ **IT IS THE ONLY WAY AN OWNER EVER SIGNS IN (README §208).**

    `app/identity/whatsapp.py` is the whole of it — a code sent to
    `restaurants.owner_phone` — and there is no second method: §42 established
    that this Meta app's Facebook Login for Business "may only request business
    permissions, so there is no identity-only Facebook sign-in to build".
    `AuthForm` offers owners nothing else.

    So a restaurant created without one has an owner who can never reach their
    own console, and **nothing downstream reports it**: `ConnectOut.owner`
    describes the Facebook identity the Embedded Signup proved, and
    `can_sign_in: true` on that reads as reassurance while being about a
    different fact entirely. The field was optional in both the wizard and this
    schema until §208 — a rep tabbing past one box was all it took.

    ⚠️ ON CREATE ONLY, like the PAN above. `RestaurantUpdate` is untouched so
    the back catalogue stays editable — a rep must be able to ADD a number to a
    restaurant that has none, which is the repair this rule makes necessary.
    """
    client, _ = staff
    refused = await _onboard(client, db, owner_phone=None)

    assert refused.status_code == 422
    # The refusal has to say WHY, not just which field: "required" invites a
    # rep to type any number that passes, and the point is that it is the
    # owner's.
    assert "sign in" in refused.text


async def test_the_number_can_still_be_added_to_an_older_restaurant(staff, db):
    """The other half of "on create only": the repair path has to work, or the
    rule locks out exactly the restaurants it exists to fix."""
    client, _ = staff
    created = (await _onboard(client, db)).json()["restaurant"]

    # A row from before the rule, imitated the only way one can be now.
    restaurant = await _only(db)
    restaurant.owner_phone = None
    await db.commit()

    answer = await client.patch(
        f"/api/admin/restaurants/{created['id']}",
        json={"owner_phone": "919000000002"},
    )

    assert answer.status_code == 200
    await db.refresh(restaurant)
    assert restaurant.owner_phone == "919000000002"
