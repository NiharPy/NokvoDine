"""`GET /api/discovery/search` — matching, ranking, and what it refuses to say.

The endpoint function is called directly rather than over HTTP. Its only
dependency is the session, which is passed in; going through an ASGI client
would test FastAPI's routing, which is not the thing at risk here.
"""

from __future__ import annotations

import pytest
import pytest_asyncio

from app.api.discovery import search
from tests.discovery.conftest import add_item, add_restaurant


@pytest.mark.asyncio
async def test_short_query_returns_empty_not_an_error(db):
    """One keystroke is not a query.

    The caller fires this on every keypress, so a 422 for "b" would mean the
    search box spends most of its life displaying an error.
    """
    await add_restaurant(db, "bawarchi", "Bawarchi")

    for term in ("", " ", "b"):
        result = await search(db=db, q=term)
        assert result.restaurants == []
        assert result.dishes == []


@pytest.mark.asyncio
async def test_matches_restaurant_by_name_cuisine_and_area(db):
    await add_restaurant(
        db,
        "deccan-dum-house",
        "Deccan Dum House",
        cuisine="Hyderabadi",
        area="Within 6 km of Tolichowki, Hyderabad",
    )

    assert (await search(db=db, q="deccan")).restaurants[0].slug == "deccan-dum-house"
    assert (await search(db=db, q="hyderabadi")).restaurants[0].slug == "deccan-dum-house"
    assert (await search(db=db, q="tolichowki")).restaurants[0].slug == "deccan-dum-house"


@pytest.mark.asyncio
async def test_matches_dish_by_name_description_and_tag(db):
    restaurant = await add_restaurant(db, "r", "Kitchen")
    await add_item(
        db,
        restaurant,
        "Chepala Pulusu",
        description="Andhra fish curry",
        tags=["tangy", "spicy"],
    )

    assert (await search(db=db, q="chepala")).dishes[0].name == "Chepala Pulusu"
    assert (await search(db=db, q="fish curry")).dishes[0].name == "Chepala Pulusu"
    assert (await search(db=db, q="tangy")).dishes[0].name == "Chepala Pulusu"


@pytest.mark.asyncio
async def test_unavailable_items_are_not_offered(db):
    """A sold-out dish in a search result is a promise the kitchen cannot keep."""
    restaurant = await add_restaurant(db, "r", "Kitchen")
    await add_item(db, restaurant, "Mutton Biryani", available=False)
    await add_item(db, restaurant, "Chicken Biryani", available=True)

    names = [d.name for d in (await search(db=db, q="biryani")).dishes]
    assert names == ["Chicken Biryani"]


@pytest.mark.asyncio
async def test_wildcards_in_the_query_are_escaped(db):
    """`%` is a LIKE wildcard, so an unescaped one matches the whole table.

    A diner typing "50% off" would otherwise widen their own query into a scan
    that returns everything — which reads as a broken search, and is a free
    table dump on a public endpoint.
    """
    restaurant = await add_restaurant(db, "r", "Kitchen")
    await add_item(db, restaurant, "Paneer Tikka")

    assert (await search(db=db, q="%%")).dishes == []
    assert (await search(db=db, q="__")).dishes == []


@pytest.mark.asyncio
async def test_distance_is_computed_only_when_both_points_are_known(db):
    """`Restaurant.latitude` is nullable, and a guessed distance reads as measured."""
    await add_restaurant(
        db, "near", "Near Kitchen", latitude=17.4374, longitude=78.4487
    )
    await add_restaurant(db, "unknown", "Unknown Kitchen")

    # Diner at the first restaurant's own coordinates.
    hits = {
        r.slug: r
        for r in (await search(db=db, q="kitchen", lat=17.4374, lng=78.4487)).restaurants
    }
    assert hits["near"].distance_km == 0.0
    assert hits["unknown"].distance_km is None

    # No diner location: nobody gets a distance, including the one with coords.
    without = {r.slug: r for r in (await search(db=db, q="kitchen")).restaurants}
    assert without["near"].distance_km is None


@pytest.mark.asyncio
async def test_nearer_restaurant_ranks_first_and_unknown_distance_ranks_last(db):
    """"We don't know" must never outrank "2 km away"."""
    await add_restaurant(db, "far", "Kitchen Far", latitude=17.50, longitude=78.50)
    await add_restaurant(db, "near", "Kitchen Near", latitude=17.4374, longitude=78.4487)
    await add_restaurant(db, "nowhere", "Kitchen Nowhere")

    order = [
        r.slug
        for r in (await search(db=db, q="kitchen", lat=17.4374, lng=78.4487)).restaurants
    ]
    assert order == ["near", "far", "nowhere"]


@pytest.mark.asyncio
async def test_what_the_diner_typed_ranks_above_a_substring_match(db):
    restaurant = await add_restaurant(db, "r", "Kitchen")
    await add_item(db, restaurant, "Butter Naan")
    await add_item(db, restaurant, "Naan Basket")

    assert [d.name for d in (await search(db=db, q="naan")).dishes] == [
        "Naan Basket",
        "Butter Naan",
    ]


@pytest.mark.asyncio
async def test_demo_listings_are_flagged_rather_than_hidden(db):
    """Every seeded restaurant is a demo today, so filtering them empties the
    search. The flag is how the UI keeps the promise instead."""
    await add_restaurant(db, "demo", "Demo Kitchen", is_demo=True)
    await add_restaurant(db, "real", "Real Kitchen", is_demo=False)

    hits = {r.slug: r.is_demo for r in (await search(db=db, q="kitchen")).restaurants}
    assert hits == {"demo": True, "real": False}


@pytest.mark.asyncio
async def test_payload_carries_no_private_data(db):
    """This is the only public endpoint in the application.

    Anything added to these models later is visible to anyone the moment it is
    added to a response schema, so the field list is asserted rather than
    assumed.
    """
    restaurant = await add_restaurant(
        db, "r", "Kitchen", whatsapp_phone="919000000101"
    )
    await add_item(db, restaurant, "Paneer Tikka")

    result = await search(db=db, q="kitchen")
    assert set(result.restaurants[0].model_dump()) == {
        "slug",
        "name",
        "cuisine",
        "area",
        "distance_km",
        "whatsapp_phone",
        "is_demo",
    }

    dish = (await search(db=db, q="paneer")).dishes[0]
    assert set(dish.model_dump()) == {
        "id",
        "name",
        "description",
        "price_paise",
        "veg",
        "spice",
        "restaurant_slug",
        "restaurant_name",
        "restaurant_whatsapp_phone",
        "is_demo",
    }


@pytest.mark.asyncio
async def test_limit_caps_each_group_independently(db):
    restaurant = await add_restaurant(db, "r", "Kitchen")
    for i in range(9):
        await add_item(db, restaurant, f"Naan {i}", slug=f"naan-{i}")

    assert len((await search(db=db, q="naan", limit=4)).dishes) == 4


@pytest.mark.asyncio
async def test_a_dish_carries_its_kitchen_s_whatsapp(db):
    """The handoff has to work from the row a diner actually picked.

    Searching "biryani" returns dishes, not venues, so a dish that cannot say
    which number to open leaves the commonest result in the list unable to
    finish the journey discovery exists to start.
    """
    restaurant = await add_restaurant(
        db, "deccan", "Deccan Dum House", whatsapp_phone="919000000101"
    )
    await add_item(db, restaurant, "Chicken Dum Biryani")

    dish = (await search(db=db, q="biryani")).dishes[0]
    assert dish.restaurant_whatsapp_phone == "919000000101"


# ------------------------------------------------------------------- spelling


@pytest_asyncio.fixture
async def biryani_menu(db):
    """Three biryanis at one kitchen — enough to separate right from nearly."""
    restaurant = await add_restaurant(db, "d", "Deccan Dum House", cuisine="Hyderabadi")
    for name in ("Chicken Dum Biryani", "Mutton Dum Biryani", "Veg Biryani"):
        await add_item(db, restaurant, name)
    await add_item(db, restaurant, "Phirni")
    return restaurant


@pytest.mark.parametrize(
    "spelling", ["biryani", "biriyani", "briyani", "birayani", "BIRYANI"]
)
@pytest.mark.asyncio
async def test_a_misspelt_biryani_still_finds_biryani(db, biryani_menu, spelling):
    """One letter used to be the whole difference.

    `biryani` matched three dishes and `biriyani` matched none. README §25
    records that for Indic-language diners this variance is the norm, not an
    edge case, so substring matching alone is not a search.
    """
    dishes = (await search(db=db, q=spelling)).dishes
    assert len(dishes) == 3


@pytest.mark.asyncio
async def test_fuzzy_matching_does_not_lose_the_qualifier(db, biryani_menu):
    """The failure the cart resolver's completeness rule exists to prevent.

    Matching on any word overlap would turn "mutton biriyani" into Chicken
    Biryani — a different dish, confidently.
    """
    for query, expected in [
        ("mutton biriyani", "Mutton Dum Biryani"),
        ("chicken biriyani", "Chicken Dum Biryani"),
        ("veg biriyani", "Veg Biryani"),
    ]:
        dishes = (await search(db=db, q=query)).dishes
        assert [d.name for d in dishes] == [expected], query


@pytest.mark.asyncio
async def test_a_dish_that_is_not_on_the_menu_still_finds_nothing(db, biryani_menu):
    """Fuzzy matching must not become "matches everything".

    `phirni` is the closest genuinely different word to `biryani` on this menu
    (0.615 against a 0.70 threshold) and must stay separate; `prawn biryani`
    names a dish this kitchen does not cook.
    """
    assert (await search(db=db, q="prawn biryani")).dishes == []
    assert (await search(db=db, q="pizza")).dishes == []
    # ...and the near-miss word still finds only itself.
    assert [d.name for d in (await search(db=db, q="phirni")).dishes] == ["Phirni"]


@pytest.mark.asyncio
async def test_exact_matching_still_wins_and_fuzzy_never_runs(db, biryani_menu):
    """The fallback is a fallback. A query that matches exactly must not pay
    for a scan, and must not pick up near-misses it did not ask for."""
    dishes = (await search(db=db, q="dum")).dishes
    assert {d.name for d in dishes} == {"Chicken Dum Biryani", "Mutton Dum Biryani"}


@pytest.mark.asyncio
async def test_a_misspelt_restaurant_is_found_too(db, biryani_menu):
    assert (await search(db=db, q="decan")).restaurants[0].slug == "d"
    assert (await search(db=db, q="hyderbadi")).restaurants[0].slug == "d"


@pytest.mark.asyncio
async def test_a_cuisine_that_merely_looks_like_the_query_is_not_a_match(db):
    """Found on live data: searching "biriyani" returned **Osmania Bake
    House**, whose cuisine is "Irani".

    `biryani`/`irani` scores 0.833 — above a threshold measured on dish words,
    where that pair did not exist. No ratio separates it from jamun/jamoon at
    0.727, so the guard is length, not similarity.
    """
    await add_restaurant(db, "osmania", "Osmania Bake House", cuisine="Irani Cafe")
    deccan = await add_restaurant(db, "deccan", "Deccan Dum House", cuisine="Hyderabadi")
    await add_item(db, deccan, "Chicken Dum Biryani")

    found = await search(db=db, q="biriyani")
    assert [r.slug for r in found.restaurants] == []
    assert [d.name for d in found.dishes] == ["Chicken Dum Biryani"]


@pytest.mark.asyncio
async def test_real_variants_still_survive_the_length_guard(db):
    """The guard must cost nothing on the pairs it was chosen to preserve."""
    await add_restaurant(db, "deccan", "Deccan Dum House", cuisine="Hyderabadi")
    assert (await search(db=db, q="decan")).restaurants[0].slug == "deccan"
    assert (await search(db=db, q="hyderbadi")).restaurants[0].slug == "deccan"


# ------------------------------------------------- support standing in the sort
#
# ⚠️ THE FIRST REPUTATION SIGNAL IN THIS RANKING. It was prefix match, then
# distance, then alphabet — three facts, none of them a judgement. A restaurant
# sitting on unanswered support tickets now ranks below an equivalent kitchen
# that has answered theirs.
#
# Three properties make that defensible rather than arbitrary, and each has a
# test below: it is BOUNDED and never hides anybody, it is REVERSIBLE the moment
# a ticket is answered, and it sits BELOW the prefix match so somebody who typed
# a restaurant's name still gets that restaurant.


async def _overdue_ticket(db, restaurant_id: int, *, hours: float = 30.0):
    """One unanswered ticket, aged past the SLA."""
    from datetime import UTC, datetime, timedelta

    from app.models.order import Order
    from app.models.support import SupportTicket

    import secrets

    order = Order(
        restaurant_id=restaurant_id,
        # Unique per call: `orders.code` is unique, and these helpers are used
        # several times in one test to pile up overdue tickets.
        code=f"NDR{secrets.token_hex(3).upper()}",
        diner_wa_id="919000000009",
        status="preparing",
        subtotal_paise=1,
        tax_paise=0,
        delivery_paise=0,
        total_paise=1,
    )
    db.add(order)
    await db.commit()
    await db.refresh(order)

    ticket = SupportTicket(
        restaurant_id=restaurant_id,
        order_id=order.id,
        diner_wa_id="919000000009",
        body="Nobody has replied to me",
        created_at=datetime.now(UTC) - timedelta(hours=hours),
    )
    db.add(ticket)
    await db.commit()
    await db.refresh(ticket)
    return ticket


@pytest.mark.asyncio
async def test_a_kitchen_behind_on_support_ranks_below_an_equal_one(db):
    """Same distance, same relevance — the only difference is who answered."""
    behind = await add_restaurant(
        db, "behind", "Alpha Kitchen", latitude=17.4374, longitude=78.4487
    )
    await add_restaurant(
        db, "ontop", "Beta Kitchen", latitude=17.4374, longitude=78.4487
    )
    await _overdue_ticket(db, behind.id)

    hits = (await search(db=db, q="kitchen", lat=17.4374, lng=78.4487)).restaurants

    # Alphabetically "Alpha" would win; the overdue ticket is what moves it.
    assert [r.slug for r in hits] == ["ontop", "behind"]


@pytest.mark.asyncio
async def test_answering_puts_them_straight_back(db):
    """⚠️ REVERSIBLE, because the penalty is computed from live rows rather than
    accumulated into a stored score. There is nothing to forgive and nothing to
    decay — answering is the whole remedy."""
    from app.support import service as support

    behind = await add_restaurant(
        db, "behind", "Alpha Kitchen", latitude=17.4374, longitude=78.4487
    )
    await add_restaurant(
        db, "ontop", "Beta Kitchen", latitude=17.4374, longitude=78.4487
    )
    ticket = await _overdue_ticket(db, behind.id)

    support.answer(ticket, response="Sorry, refunded")
    await db.commit()

    hits = (await search(db=db, q="kitchen", lat=17.4374, lng=78.4487)).restaurants
    assert [r.slug for r in hits] == ["behind", "ontop"]


@pytest.mark.asyncio
async def test_a_fresh_ticket_costs_nothing(db):
    """The SLA is a day. A restaurant is not penalised for not having replied
    yet — only for not having replied."""
    behind = await add_restaurant(
        db, "behind", "Alpha Kitchen", latitude=17.4374, longitude=78.4487
    )
    await add_restaurant(
        db, "ontop", "Beta Kitchen", latitude=17.4374, longitude=78.4487
    )
    await _overdue_ticket(db, behind.id, hours=1.0)

    hits = (await search(db=db, q="kitchen", lat=17.4374, lng=78.4487)).restaurants
    assert [r.slug for r in hits] == ["behind", "ontop"]


@pytest.mark.asyncio
async def test_somebody_who_typed_the_name_still_gets_that_restaurant(db):
    """⚠️ THE PENALTY SITS BELOW THE PREFIX MATCH, DELIBERATELY. Being behind on
    support should cost a kitchen DISCOVERY — being found by people who did not
    know about them — not the diners who are looking for them by name."""
    behind = await add_restaurant(
        db, "behind", "Zaiqa Kitchen", latitude=17.4374, longitude=78.4487
    )
    await add_restaurant(
        db, "other", "Aaa Kitchen", latitude=17.4374, longitude=78.4487
    )
    await _overdue_ticket(db, behind.id)
    await _overdue_ticket(db, behind.id, hours=40)
    await _overdue_ticket(db, behind.id, hours=50)

    hits = (await search(db=db, q="zaiqa", lat=17.4374, lng=78.4487)).restaurants

    assert hits[0].slug == "behind"


@pytest.mark.asyncio
async def test_the_worst_offender_is_ranked_down_and_never_hidden(db):
    """⚠️ BOUNDED. The worst a restaurant can score sorts it below equivalent
    kitchens; it is never removed, because nobody could then tell "ranked down"
    from "closed"."""
    behind = await add_restaurant(
        db, "behind", "Alpha Kitchen", latitude=17.4374, longitude=78.4487
    )
    for hours in (30, 40, 50, 60, 70, 80):
        await _overdue_ticket(db, behind.id, hours=hours)

    hits = (await search(db=db, q="kitchen", lat=17.4374, lng=78.4487)).restaurants

    assert [r.slug for r in hits] == ["behind"], "a penalised kitchen must still appear"
