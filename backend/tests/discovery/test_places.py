"""`find_places` — the same public data, grouped the way a card renders it.

Called directly rather than over HTTP, for the reason `test_search.py` gives:
the only dependency is the session, and going through an ASGI client would
test FastAPI's routing instead of the thing at risk.

`/places` is PUBLIC, like `/search`. The payload-shape tests below are the
same guard `test_payload_carries_no_private_data` provides there, and exist
for the same reason: a column added to `Restaurant` or `MenuItem` must not be
able to become world-readable by being added to a response schema.
"""

from __future__ import annotations

from datetime import time

import pytest

from app.api.discovery import Place, PlaceDish, find_places, place_menu, places
from app.discovery.query import Craving
from tests.discovery.conftest import add_item, add_restaurant


async def _biryani_city(db):
    """Two kitchens that both do biryani, and one that does not."""
    deccan = await add_restaurant(
        db,
        "deccan-dum-house",
        "Deccan Dum House",
        cuisine="Hyderabadi",
        area="Within 6 km of Tolichowki, Hyderabad",
        latitude=17.3985,
        longitude=78.4012,
        whatsapp_phone="919000000101",
        is_demo=True,
        hours="11:30 - 23:30",
        opens_at=time(11, 30),
        closes_at=time(23, 30),
        prep_time_minutes=40,
    )
    await add_item(
        db,
        deccan,
        "Chicken Dum Biryani",
        price_paise=34000,
        veg=False,
        spice="hot",
        popular=True,
        description="Sealed-pot basmati",
    )
    await add_item(
        db, deccan, "Veg Dum Biryani", price_paise=26000, veg=True, spice="medium"
    )
    await add_item(db, deccan, "Mirchi Ka Salan", price_paise=12000, spice="hot")

    charminar = await add_restaurant(
        db,
        "charminar-charcoal",
        "Charminar Charcoal",
        cuisine="Mughlai",
        area="Within 6 km of Old City, Hyderabad",
        whatsapp_phone="919000000103",
    )
    await add_item(db, charminar, "Mutton Biryani", price_paise=46000, veg=False)

    green = await add_restaurant(db, "green-fork", "Green Fork", cuisine="Salads")
    await add_item(db, green, "Quinoa Bowl", price_paise=32000, veg=True)
    return deccan, charminar, green


@pytest.mark.asyncio
async def test_dishes_are_grouped_under_the_kitchen_that_cooks_them(db):
    """The whole point of this shape.

    `/search` returns a flat list of dishes; a diner reading it cannot tell
    that two of them are from the same kitchen, and a dish with no kitchen
    under it cannot be ordered.
    """
    await _biryani_city(db)

    found = await find_places(db, Craving(terms=("biryani",)))

    # Deccan leads: both are dish matches at unknown distance, and one of
    # them has a dish the kitchen marks popular.
    assert [p.slug for p in found] == ["deccan-dum-house", "charminar-charcoal"]
    deccan = next(p for p in found if p.slug == "deccan-dum-house")
    assert {d.name for d in deccan.dishes} == {
        "Chicken Dum Biryani",
        "Veg Dum Biryani",
    }
    # Not the salan: it does not match, and a card that pads itself with
    # unrelated dishes stops explaining why the kitchen is on the screen.
    assert "Mirchi Ka Salan" not in {d.name for d in deccan.dishes}


@pytest.mark.asyncio
async def test_an_empty_craving_costs_no_query(db):
    """Distinct from "searched and found nothing" — this one never asks."""
    await _biryani_city(db)
    assert await find_places(db, Craving()) == []


@pytest.mark.asyncio
async def test_a_craving_of_pure_constraints_still_finds_kitchens(db):
    """"Vegetarian dinner for two" has no keyword and is a real query."""
    await _biryani_city(db)

    found = await find_places(db, Craving(veg=True))

    assert found, "a filter-only craving must still return kitchens"
    assert all(d.veg for p in found for d in p.dishes)


@pytest.mark.asyncio
async def test_constraints_filter_rather_than_rank(db):
    """README §26's rule: a hard constraint never merely lowers a score.

    A diner who said vegetarian is not shown a chicken dish further down.
    """
    await _biryani_city(db)

    found = await find_places(db, Craving(terms=("biryani",), veg=True))

    assert [p.slug for p in found] == ["deccan-dum-house"]
    assert [d.name for d in found[0].dishes] == ["Veg Dum Biryani"]


@pytest.mark.asyncio
async def test_a_price_ceiling_is_applied_in_the_query_not_after_it(db):
    await _biryani_city(db)

    found = await find_places(
        db, Craving(terms=("biryani",), max_price_paise=30000)
    )

    assert [d.name for p in found for d in p.dishes] == ["Veg Dum Biryani"]


@pytest.mark.asyncio
async def test_spice_is_a_range_and_an_ungraded_dish_is_never_promised(db):
    """`spice` is nullable, and a dish nobody has graded is not evidence.

    Excluded from BOTH directions: it cannot be promised as hot, and it cannot
    be promised as gentle to someone avoiding heat.
    """
    kitchen = await add_restaurant(db, "k", "Kitchen")
    await add_item(db, kitchen, "Fiery Curry", spice="hot")
    await add_item(db, kitchen, "Middling Curry", spice="medium")
    await add_item(db, kitchen, "Gentle Curry", spice="mild")
    await add_item(db, kitchen, "Ungraded Curry", spice=None)

    hot = await find_places(db, Craving(terms=("curry",), spice="hot"))
    assert {d.name for d in hot[0].dishes} == {"Fiery Curry", "Middling Curry"}

    mild = await find_places(db, Craving(terms=("curry",), spice="mild"))
    assert {d.name for d in mild[0].dishes} == {"Gentle Curry"}


@pytest.mark.asyncio
async def test_a_kitchen_matched_by_name_still_carries_dishes(db):
    """A card with nothing under it does not say why it is on the screen."""
    await _biryani_city(db)

    found = await find_places(db, Craving(terms=("charcoal",)))

    assert [p.slug for p in found] == ["charminar-charcoal"]
    assert found[0].matched_on == "name"
    assert found[0].dishes, "a name match must still show what they cook"


@pytest.mark.asyncio
async def test_matched_on_names_the_field_the_words_actually_hit(db):
    await _biryani_city(db)

    assert (await find_places(db, Craving(terms=("biryani",))))[0].matched_on == "dish"
    assert (await find_places(db, Craving(terms=("mughlai",))))[0].matched_on == "cuisine"
    assert (await find_places(db, Craving(terms=("tolichowki",))))[0].matched_on == "area"


@pytest.mark.asyncio
async def test_a_dish_match_outranks_a_name_match(db):
    """A diner who typed a dish wants the kitchen that cooks it."""
    dish_match = await add_restaurant(db, "zzz-kitchen", "Zzz Kitchen")
    await add_item(db, dish_match, "Paneer Tikka")
    name_match = await add_restaurant(db, "aaa-paneer", "Aaa Paneer House")
    await add_item(db, name_match, "Masala Dosa", slug="md")

    found = await find_places(db, Craving(terms=("paneer",)))

    assert found[0].slug == "zzz-kitchen"


async def _three_kitchens(db):
    """Two inside the radius, one 15 km away, one with no coordinates."""
    for slug, lat, lng in (
        ("far", 17.50, 78.50),          # ~15 km
        ("mid", 17.4180, 78.4000),      # ~2 km
        ("near", 17.4001, 78.4001),     # next door
        ("nowhere", None, None),
    ):
        kitchen = await add_restaurant(
            db, slug, slug.title(), latitude=lat, longitude=lng
        )
        await add_item(db, kitchen, f"{slug} biryani", slug=f"{slug}-b")


@pytest.mark.asyncio
async def test_the_radius_binds_the_bots_cards_too(db):
    """⚠️ EVERY KITCHEN THE BOT NAMES IS A RECOMMENDATION.

    It arrives as a card, under prose telling the diner which one to pick. A
    bot recommending somewhere 15 km away while the marketplace beneath it caps
    at 3 would make the cap a decoration. README §64.
    """
    await _three_kitchens(db)

    found = await find_places(
        db, Craving(terms=("biryani",)), lat=17.40, lng=78.40
    )

    assert [p.slug for p in found] == ["near", "mid"]
    assert all(p.distance_km <= 3.0 for p in found)


@pytest.mark.asyncio
async def test_a_kitchen_with_no_coordinates_is_not_placed_at_zero(db):
    """"We don't know" must never be read as "next door".

    ⚠️ THE CAP IS WHY THIS MATTERS MORE THAN IT USED TO. A null distance read as
    zero would not merely sort first now — it would pass a radius filter it has
    no evidence of passing, which is how an unlocated kitchen ends up presented
    as a nearby recommendation.
    """
    await _three_kitchens(db)

    located = await find_places(
        db, Craving(terms=("biryani",)), lat=17.40, lng=78.40
    )
    assert "nowhere" not in [p.slug for p in located]

    # With no coordinates there is no distance to test anything against, so
    # every kitchen is a candidate again and the unknown one sorts LAST.
    everywhere = await find_places(db, Craving(terms=("biryani",)))
    assert everywhere[-1].slug == "nowhere"
    assert everywhere[-1].distance_km is None


@pytest.mark.asyncio
async def test_dish_count_is_the_true_total_not_the_capped_list(db):
    """"+4 more" has to be a fact. It is what the client fetches on."""
    kitchen = await add_restaurant(db, "many", "Many Biryanis")
    for i in range(7):
        await add_item(db, kitchen, f"Biryani {i}", slug=f"b{i}", price_paise=10000 + i)

    found = await find_places(db, Craving(terms=("biryani",)))

    assert len(found[0].dishes) == 3
    assert found[0].dish_count == 7


@pytest.mark.asyncio
async def test_a_filter_only_craving_is_not_silently_truncated(db):
    """Found live, and the symptom was subtler than a missing dish.

    "Vegetarian dinner for two" matches roughly half the database, so a
    sixty-row scan returned Deccan Dum House with two of its three vegetarian
    dishes — and `dish_count` was truncated with them, so the card believed it
    was showing everything and offered NO expand control. The third dish was
    unreachable, and nothing on screen said so.
    """
    for r in range(4):
        kitchen = await add_restaurant(db, f"k{r}", f"Kitchen {r}")
        for i in range(25):
            await add_item(
                db,
                kitchen,
                f"Dish {r}-{i}",
                slug=f"d{r}-{i}",
                veg=True,
                # Ascending price, so a naive cap would drop the dearest — the
                # shape of the live failure.
                price_paise=10000 + i * 1000,
            )

    found = await find_places(db, Craving(veg=True), limit=10)

    assert sum(p.dish_count for p in found) == 100
    assert all(p.dish_count == 25 for p in found)


@pytest.mark.asyncio
async def test_popular_dishes_lead_the_card(db):
    kitchen = await add_restaurant(db, "k", "Kitchen")
    await add_item(db, kitchen, "Cheap Biryani", slug="c", price_paise=10000)
    await add_item(db, kitchen, "Famous Biryani", slug="f", price_paise=90000, popular=True)

    found = await find_places(db, Craving(terms=("biryani",)))

    assert found[0].dishes[0].name == "Famous Biryani"


@pytest.mark.asyncio
async def test_open_now_is_none_rather_than_false_when_hours_are_unknown(db):
    """"We don't know" and "it is shut" are different sentences to a diner.

    Every restaurant row that predates the discovery fields has NULL hours,
    and none of them should render as closed.
    """
    silent = await add_restaurant(db, "silent", "No Hours Kitchen")
    await add_item(db, silent, "Biryani", slug="a")

    found = await find_places(db, Craving(terms=("biryani",)))

    assert found[0].open_now is None
    assert found[0].opens_at is None


@pytest.mark.asyncio
async def test_open_now_handles_the_kitchen_that_closes_after_midnight(db):
    """17:00-01:00 is an ordinary Old City kitchen, not an edge case.

    Delegated to `is_open_at` in `app/orders/admission.py`, which already owns
    the wrap-around reasoning — this asserts the wiring, not the arithmetic.
    """
    overnight = await add_restaurant(
        db,
        "overnight",
        "Charcoal",
        opens_at=time(17, 0),
        closes_at=time(1, 0),
        hours="17:00 - 01:00",
    )
    await add_item(db, overnight, "Biryani", slug="a")

    found = await find_places(db, Craving(terms=("biryani",)))

    assert found[0].open_now in (True, False)
    assert found[0].opens_at == "17:00"


@pytest.mark.asyncio
async def test_a_demo_listing_is_flagged_not_filtered(db):
    """Every seeded restaurant is a demo, so filtering returns nothing.

    The flag rides in the payload and the CLIENT must print it: a demo listing
    shown as a real business is a restaurant that cannot fill the order.
    """
    await _biryani_city(db)

    found = await find_places(db, Craving(terms=("biryani",)))

    assert any(p.is_demo for p in found)


@pytest.mark.asyncio
async def test_the_kitchens_own_whatsapp_rides_on_the_card(db):
    """The handoff is the whole product: discovery finds it, they order there."""
    await _biryani_city(db)

    found = await find_places(db, Craving(terms=("biryani",)))

    assert next(p for p in found if p.slug == "deccan-dum-house").whatsapp_phone == (
        "919000000101"
    )


@pytest.mark.asyncio
async def test_the_locality_is_parsed_out_of_the_delivery_sentence(db):
    """`delivery_area` is a sentence; a card has one line for it."""
    await _biryani_city(db)

    found = await find_places(db, Craving(terms=("biryani",)))
    deccan = next(p for p in found if p.slug == "deccan-dum-house")

    assert deccan.locality == "Tolichowki"
    assert deccan.area == "Within 6 km of Tolichowki, Hyderabad"


@pytest.mark.asyncio
async def test_a_delivery_area_that_is_not_a_sentence_survives_unparsed(db):
    kitchen = await add_restaurant(db, "k", "Kitchen", area="Banjara Hills")
    await add_item(db, kitchen, "Biryani", slug="a")

    found = await find_places(db, Craving(terms=("biryani",)))

    assert found[0].locality == "Banjara Hills"


@pytest.mark.asyncio
async def test_misspelt_dishes_still_find_their_kitchen(db):
    """README §29: for Indic-language diners this variance is the norm.

    Fallback only, and the length guard that live data forced comes with it —
    `biriyani` must not reach a kitchen whose cuisine is "Irani".
    """
    await _biryani_city(db)
    irani = await add_restaurant(db, "osmania", "Osmania Bake House", cuisine="Irani")
    await add_item(db, irani, "Osmania Biscuit", slug="ob")

    for spelling in ("biriyani", "briyani", "birayani"):
        found = await find_places(db, Craving(terms=(spelling,)))
        assert {p.slug for p in found} == {"deccan-dum-house", "charminar-charcoal"}, (
            spelling
        )


@pytest.mark.asyncio
async def test_every_term_must_match_or_mutton_biryani_becomes_chicken(db):
    """The decision this function most depends on.

    Matching on ANY word overlap is exactly how "mutton biriyani" returns
    Chicken Biryani — README §29 records it as the failure the cart resolver's
    completeness rule was borrowed to prevent, and `test_search.py` pins the
    same property for `/search`. An OR here answers "prawn biryani" with every
    biryani in the city, and looks like a working search while doing it.
    """
    await _biryani_city(db)

    found = await find_places(db, Craving(terms=("mutton", "biryani")))

    assert [d.name for p in found for d in p.dishes] == ["Mutton Biryani"]


@pytest.mark.asyncio
async def test_a_term_may_be_satisfied_by_the_kitchen_rather_than_the_dish(db):
    """The other half of the rule.

    "Hyderabadi biryani" is one craving spanning two tables: no dish is called
    "hyderabadi" and no restaurant is called "biryani". Requiring both terms of
    a single column finds nothing a diner would accept.
    """
    await _biryani_city(db)

    found = await find_places(db, Craving(terms=("hyderabadi", "biryani")))

    assert [p.slug for p in found] == ["deccan-dum-house"]
    assert {d.name for d in found[0].dishes} == {
        "Chicken Dum Biryani",
        "Veg Dum Biryani",
    }


@pytest.mark.asyncio
async def test_a_kitchen_with_no_menu_never_becomes_a_card(db):
    """A card whose only content is a name tells a diner nothing.

    Kitchens are reached THROUGH their dishes here, so this falls out of the
    query rather than being enforced — stated as a test because it is a
    product decision, not an accident of the join.
    """
    empty = await add_restaurant(db, "paper-only", "Paper Only Biryani")
    assert empty.slug == "paper-only"

    assert await find_places(db, Craving(terms=("biryani",))) == []


@pytest.mark.asyncio
async def test_a_misspelt_dish_is_still_reported_as_a_dish_match(db):
    """`matched_on` drives the ranking, so it has to survive the fallback.

    "mutton biriyani" reaches Mutton Dum Biryani only through the similarity
    rule. Reported as a NAME match it would be ranked below any kitchen whose
    menu happened to contain the word exactly — the diner's own spelling would
    demote the dish they asked for.
    """
    await _biryani_city(db)

    found = await find_places(db, Craving(terms=("mutton", "biriyani")))

    assert [p.matched_on for p in found] == ["dish"]


@pytest.mark.asyncio
async def test_a_query_that_matches_nothing_returns_nothing(db):
    """No cards at all, which is what the client reads as "nothing matched"."""
    await _biryani_city(db)
    assert await find_places(db, Craving(terms=("prawn", "biryani"))) == []


@pytest.mark.asyncio
async def test_wildcards_cannot_widen_a_query_into_a_table_dump(db):
    """`%` and `_` are LIKE wildcards, and this endpoint is public."""
    await _biryani_city(db)

    for hostile in ("%", "%%", "_", "%biryani%"):
        assert await find_places(db, Craving(terms=(hostile,))) == []


@pytest.mark.asyncio
async def test_the_place_payload_carries_no_private_data(db):
    """Asserted as an EXACT set, not a subset — that is the whole point.

    A field added to `Restaurant` cannot become world-readable by being added
    to `Place` without this failing first.
    """
    await _biryani_city(db)

    found = await find_places(db, Craving(terms=("biryani",)))
    place = next(p for p in found if p.slug == "deccan-dum-house")

    assert set(place.model_dump()) == {
        "slug",
        "name",
        "cuisine",
        "area",
        "locality",
        "distance_km",
        "whatsapp_phone",
        "is_demo",
        "hours",
        "opens_at",
        "prep_time_minutes",
        "open_now",
        "accepts_orders",
        "dishes",
        "dish_count",
        "matched_on",
    }
    assert set(place.dishes[0].model_dump()) == {
        "id",
        "name",
        "description",
        "price_paise",
        "veg",
        "spice",
        "popular",
        "image_url",
        "tags",
    }


@pytest.mark.asyncio
async def test_nothing_about_money_a_diner_would_be_charged_is_published(db):
    """`/dine` does not price an order, so it does not publish the inputs.

    Fees, minimums and the tax rate belong to the surface that takes the
    order, which is the restaurant's own WhatsApp.
    """
    fields = set(Place.model_fields) | set(PlaceDish.model_fields)

    assert not fields & {
        "delivery_fee_paise",
        "min_order_paise",
        "tax_rate",
        "max_concurrent_orders",
        "acceptance_sla_minutes",
        "ingredients",
        "calories",
        "protein_g",
        "carbs_g",
        "fat_g",
    }


# ------------------------------------------------------------------ endpoints


@pytest.mark.asyncio
async def test_the_endpoint_parses_a_whole_sentence(db):
    await _biryani_city(db)

    result = await places(db=db, q="best veg biryani near me")

    assert result.query == "biryani"
    assert [p.slug for p in result.places] == ["deccan-dum-house"]


@pytest.mark.asyncio
async def test_explicit_filters_override_what_the_sentence_said(db):
    """This is what lets the client re-run the card set it already shows.

    It holds the extracted terms and the resolved filters, and passing both
    back must reproduce the same kitchens — plus distances.
    """
    await _biryani_city(db)

    result = await places(db=db, q="biryani", veg=True)

    assert [d.name for p in result.places for d in p.dishes] == ["Veg Dum Biryani"]


@pytest.mark.asyncio
async def test_the_endpoint_answers_a_greeting_with_nothing(db):
    await _biryani_city(db)
    assert (await places(db=db, q="hi there")).places == []


@pytest.mark.asyncio
async def test_the_menu_endpoint_expands_one_kitchen(db):
    """What "+N more" fetches: the same fields, more rows."""
    await _biryani_city(db)

    menu = await place_menu(db=db, slug="deccan-dum-house")

    assert menu.name == "Deccan Dum House"
    assert {d.name for d in menu.dishes} == {
        "Chicken Dum Biryani",
        "Veg Dum Biryani",
        "Mirchi Ka Salan",
    }
    assert set(menu.dishes[0].model_dump()) == set(PlaceDish.model_fields)


@pytest.mark.asyncio
async def test_the_menu_endpoint_hides_unavailable_dishes(db):
    kitchen = await add_restaurant(db, "k", "Kitchen")
    await add_item(db, kitchen, "Sold Out", slug="s", available=False)
    await add_item(db, kitchen, "On", slug="o")

    menu = await place_menu(db=db, slug="k")

    assert [d.name for d in menu.dishes] == ["On"]


@pytest.mark.asyncio
async def test_an_unknown_slug_is_a_404_not_an_empty_menu(db):
    """An empty menu reads as "this kitchen cooks nothing", which is a lie."""
    from fastapi import HTTPException

    with pytest.raises(HTTPException) as raised:
        await place_menu(db=db, slug="no-such-kitchen")
    assert raised.value.status_code == 404
