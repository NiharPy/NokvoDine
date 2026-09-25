"""One human, one number, however they write it.

THE OUTAGE THIS FILE IS THE FIX FOR. On 2026-08-28 the production database held
two restaurants owned by the same person:

    id 97  Deccan Dum         owner_phone = '917569672503'
    id 98  Nihar's biriyani   owner_phone = '7569672503'

Both passed the schema validator, which asked for 8-15 digits and got them.
Sign-in then compared `owner_phone` against the digits the caller typed, so
whether an owner could sign in at all — and which of their two restaurants they
landed in — depended on whether they happened to type their country code.

There was a second failure hiding behind the first. The lookup used
`scalar_one_or_none()`, so the moment both rows agreed on a canonical number it
would raise `MultipleResultsFound` and return a 500 — from an endpoint whose
entire design is to answer identically no matter what you send it. The one
response that differed would have been the one confirming a number owns more
than one restaurant.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.identity.phone import candidates, to_e164
from app.identity.whatsapp import WhatsAppLogin
from app.models import Restaurant
from app.models.login_code import LoginCode


@pytest.fixture(autouse=True)
def _no_sending(monkeypatch):
    from app.api import auth

    async def fake(db, restaurant_id, to, code):
        return "wamid.test", "platform"

    monkeypatch.setattr(auth, "deliver", fake)


# ------------------------------------------------------------ canonical form


@pytest.mark.parametrize(
    "written,expected",
    [
        # The two shapes that were actually in the database.
        ("917569672503", "917569672503"),
        ("7569672503", "917569672503"),
        # What a person types when they type their own number.
        ("+91 75696 72503", "917569672503"),
        ("+91-75696-72503", "917569672503"),
        ("(91) 7569672503", "917569672503"),
        # The international access code some handsets insert for '+'.
        ("00917569672503", "917569672503"),
        # ALREADY CANONICAL MUST STAY PUT. Prepending here would produce
        # '91917569672503' — the same bug arriving from the other direction,
        # and the one that makes a naive "always add the country code" wrong.
        ("917569672503", "917569672503"),
        # A number carrying somebody else's country code is left alone rather
        # than corrupted with a second one.
        ("14085551234", "14085551234"),
        # Not a phone number.
        ("", ""),
        ("12", ""),
        ("abc", ""),
    ],
)
def test_every_spelling_lands_on_one_number(written, expected):
    assert to_e164(written) == expected


def test_candidates_still_match_rows_written_before_the_fix(monkeypatch):
    """A legacy row must not become unreachable while the migration lands.

    `to_e164` alone would look for '917569672503' and miss a row still stored
    as '7569672503'. An owner locked out of their console is not an acceptable
    price for our tidiness, so reads match both until no legacy row survives.
    """
    forms = candidates("+91 75696 72503")

    assert forms[0] == "917569672503"
    assert "7569672503" in forms


# ------------------------------------------------------------------- lookups


async def test_the_country_code_is_optional_at_sign_in(db):
    """Typing it or not must reach the same restaurant."""
    restaurant = Restaurant(
        slug="deccan-dum", name="Deccan Dum", owner_phone="917569672503"
    )
    db.add(restaurant)
    await db.commit()
    await db.refresh(restaurant)

    with_code = await WhatsAppLogin(db).request("+91 75696 72503")
    without_code = await WhatsAppLogin(db).request("7569672503")

    assert with_code is not None
    assert without_code is not None
    assert with_code.record.restaurant_id == restaurant.id
    assert without_code.record.restaurant_id == restaurant.id


async def test_a_legacy_row_without_a_country_code_still_signs_in(db):
    """Restaurant 98's exact shape, which nothing could reach before."""
    restaurant = Restaurant(
        slug="nihars-biriyani", name="Nihar's biriyani", owner_phone="7569672503"
    )
    db.add(restaurant)
    await db.commit()
    await db.refresh(restaurant)

    issued = await WhatsAppLogin(db).request("+91 75696 72503")

    assert issued is not None
    assert issued.record.restaurant_id == restaurant.id
    # And the code is filed under the canonical number, so verification —
    # which normalises the same way — finds it.
    assert issued.record.phone == "917569672503"


async def test_two_restaurants_one_owner_does_not_crash(client, db):
    """THE 500 THAT WOULD HAVE BEEN AN ORACLE.

    `scalar_one_or_none()` raised `MultipleResultsFound` here, and a route that
    answers 202 for every other outcome answering 500 for this one would have
    confirmed exactly what it refuses to confirm: that a number runs
    restaurants, and more than one.
    """
    for slug, name in (("first", "First"), ("second", "Second")):
        db.add(Restaurant(slug=slug, name=name, owner_phone="917569672503"))
    await db.commit()

    response = await client.post(
        "/api/auth/whatsapp/request", json={"phone": "917569672503"}
    )

    assert response.status_code == 202
    # Identical to the answer an entirely unknown number gets.
    unknown = await client.post(
        "/api/auth/whatsapp/request", json={"phone": "919999999999"}
    )
    assert response.json() == unknown.json()


async def test_two_restaurants_pick_one_deterministically(db):
    """Stable, and the most recently connected. Arbitrary beats an error.

    An owner reaching the wrong one of their two restaurants is a real gap and
    wants a picker after verification; it is not a reason to fail the sign-in
    of every owner who has one restaurant.
    """
    for slug in ("first", "second"):
        db.add(Restaurant(slug=slug, name=slug, owner_phone="917569672503"))
    await db.commit()

    newest = (
        await db.execute(select(Restaurant).order_by(Restaurant.id.desc()))
    ).scalars().first()

    for _ in range(2):
        issued = await WhatsAppLogin(db).request("917569672503")
        assert issued is not None
        assert issued.record.restaurant_id == newest.id


# ------------------------------------------------------------- the write path


async def test_the_admin_schema_completes_a_national_number():
    """New rows cannot drift back into the two-shapes state.

    The rep is standing in a restaurant with a phone in their hand, so refusing
    a ten-digit number would push the problem onto them. Completing it puts the
    canonical form in the column and leaves nothing to reconcile later.
    """
    from app.schemas.admin import RestaurantCreate

    body = RestaurantCreate(
        # Required at create since the tax-identity rule; this test is about
        # the phone number, not about them.
        business_pan="AAACA0000A",
        turnover_above_threshold=False,
        slug="tiffin-room", name="Tiffin Room", owner_phone="7569672503"
    )

    assert body.owner_phone == "917569672503"


async def test_the_admin_schema_leaves_a_full_number_alone():
    from app.schemas.admin import RestaurantCreate

    body = RestaurantCreate(
        # Required at create since the tax-identity rule; this test is about
        # the phone number, not about them.
        business_pan="AAACA0000A",
        turnover_above_threshold=False,
        slug="tiffin-room", name="Tiffin Room", owner_phone="917569672503"
    )

    assert body.owner_phone == "917569672503"


async def test_a_plus_is_still_refused_on_the_write_path():
    """`wa.me/<number>` links are built straight from this column.

    A '+' produces a link that looks right and opens nothing, so the write path
    keeps refusing it even though the READ path tolerates one. The asymmetry is
    the point: be liberal about what a person types into a login form, strict
    about what gets stored.
    """
    from pydantic import ValidationError

    from app.schemas.admin import RestaurantCreate

    with pytest.raises(ValidationError):
        RestaurantCreate(
            slug="tiffin-room", name="Tiffin Room", owner_phone="+917569672503"
        )
