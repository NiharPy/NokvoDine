"""The front door's recommender: a pin, a craving, and five names.

Three properties carry this feature and the rest is plumbing:

    THE PIN RIDES IN THE REPLY IDS      the bot stores nothing, and still
                                        answers a second question
    THE RADIUS BINDS EVERY NAME         a kitchen it cannot place is not a pick
    A LIKE REORDERS, A DIET FILTERS     README §26's line, on this surface

The first is the one that would rot silently. Nothing about a working
recommendation reveals whether the coordinates came back in a row id or out of
a table somebody added later — so the test that a row carries the pin is the
only thing standing between "writes nothing" and a location store nobody
decided to build.
"""

from __future__ import annotations

import pytest

from app.core.config import settings
from app.discovery.query import Craving, parse
from app.platform_bot import handler, recommend

from tests.discovery.conftest import add_item, add_restaurant

pytestmark = pytest.mark.asyncio

#: Bengaluru, near MG Road — the same point `app/chat/places.py`'s own tests
#: bias towards, so a coordinate seen in two suites means the same place.
LAT, LNG = 12.9716, 77.6169


def _shift_km(km: float) -> tuple[float, float]:
    """A point `km` north of the fixture origin. One degree of latitude is
    ~111 km everywhere, so north is the axis that needs no cosine."""
    return LAT + km / 111.0, LNG


# ------------------------------------------------------------ the reply ids


def test_a_pin_survives_a_round_trip_through_a_reply_id():
    """The whole stateless design in one assertion."""
    encoded = recommend.encode(LAT, LNG, "biryani")

    assert recommend.decode(encoded) == (LAT, LNG, "biryani")


def test_a_reply_id_stays_inside_metas_limit():
    """⚠️ 200 CHARACTERS, AND META REJECTS THE PAYLOAD WHOLE. A row id over the
    limit does not truncate like a title does — it fails the send, so every
    row goes with it and the diner gets nothing."""
    longest = recommend.encode(-12.345678, -177.987654, "x" * 40)

    assert len(longest) <= 200


@pytest.mark.parametrize(
    "junk",
    [
        None,
        "",
        "nokvo:orders",
        "nokvo:rec:notanumber:77.6:biryani",
        "nokvo:rec:12.97",
        "nokvo:rec:91.0:77.6:biryani",  # latitude off the planet
        "nokvo:rec:12.97:181.0:biryani",  # longitude off the planet
    ],
)
def test_anything_that_is_not_ours_decodes_to_nothing(junk):
    """⚠️ A REPLY ID IS DINER-SUPPLIED BY THE TIME IT COMES BACK. It arrives as
    whatever Meta echoes, so a malformed one must be indistinguishable from an
    unrecognised button — which the handler answers with the greeting, not an
    exception."""
    assert recommend.decode(junk) is None


def test_the_local_reply_id_matches_the_webhooks_one():
    """⚠️ THE DUPLICATION IN `handler.reply_id` IS PINNED HERE. It is a copy of
    `app/api/webhooks.py:reply_id`, kept because that module imports this one
    and the import would otherwise close a circle. A copy nobody compares is
    how two functions with one name start disagreeing."""
    from app.api import webhooks

    shapes = [
        {"type": "interactive", "interactive": {"type": "button_reply",
                                                "button_reply": {"id": "nokvo:nearby"}}},
        {"type": "interactive", "interactive": {"type": "list_reply",
                                                "list_reply": {"id": "nokvo:rec:1:2:x"}}},
        {"type": "text", "text": {"body": "hi"}},
        {"type": "location", "location": {"latitude": 1, "longitude": 2}},
        {},
    ]
    for shape in shapes:
        assert handler.reply_id(shape) == webhooks.reply_id(shape), shape


# -------------------------------------------------------------- the radius


async def test_a_kitchen_past_the_radius_is_never_named(db):
    """⚠️ THE RADIUS RULE, ON THIS SURFACE. `app/discovery/market.py` refuses to
    call anything outside it a recommendation; this bot puts a number in the
    sentence ("within 5 km"), which is a claim a diner can check."""
    near_lat, near_lng = _shift_km(1.0)
    far_lat, far_lng = _shift_km(settings.platform_radius_km + 3.0)

    near = await add_restaurant(
        db, "near", "Near Kitchen", latitude=near_lat, longitude=near_lng,
        whatsapp_phone="919000000001",
    )
    far = await add_restaurant(
        db, "far", "Far Kitchen", latitude=far_lat, longitude=far_lng,
        whatsapp_phone="919000000002",
    )
    for restaurant in (near, far):
        await add_item(db, restaurant, "Chicken Biryani")
    await db.commit()

    picks = await recommend.picks_for(
        db, wa_id="919999999999", lat=LAT, lng=LNG, craving=parse("biryani")
    )

    names = [pick.name for pick in picks]
    assert "Near Kitchen" in names
    assert "Far Kitchen" not in names


async def test_a_kitchen_with_no_coordinates_is_never_named(db):
    """⚠️ `None` IS NOT ZERO. `app/core/geo.py` is explicit that an unknown
    distance means "no distance is knowable" — read as zero it would put every
    ungeocoded kitchen in the country at the top of a local list."""
    placed_lat, placed_lng = _shift_km(0.5)
    await add_restaurant(
        db, "placed", "Placed Kitchen", latitude=placed_lat, longitude=placed_lng,
        whatsapp_phone="919000000003",
    )
    nowhere = await add_restaurant(db, "nowhere", "Unplaced Kitchen")
    await add_item(db, nowhere, "Chicken Biryani")
    await db.commit()

    picks = await recommend.picks_for(
        db, wa_id="919999999999", lat=LAT, lng=LNG, craving=parse("biryani")
    )

    assert "Unplaced Kitchen" not in [pick.name for pick in picks]


async def test_a_demo_listing_is_never_named(db):
    """⚠️ A CORRECTNESS REQUIREMENT, NOT BOOKKEEPING.
    `app/models/restaurant.py` says it plainly: "a demo listing presented to a
    diner as a real business is a restaurant that cannot fill the order".

    Neither `find_places` nor `market` filters these — they carry `is_demo` and
    let the caller decide, because on the web a seeded card is a populated
    marketplace. Here the card is a `wa.me` link, and the difference between
    those two surfaces is the whole reason this test exists.
    """
    lat, lng = _shift_km(0.5)
    seeded = await add_restaurant(
        db, "seeded", "Seeded Kitchen", latitude=lat, longitude=lng,
        whatsapp_phone="919000000009", is_demo=True,
    )
    real = await add_restaurant(
        db, "real", "Real Kitchen", latitude=lat, longitude=lng,
        whatsapp_phone="919000000010",
    )
    for restaurant in (seeded, real):
        await add_item(db, restaurant, "Chicken Biryani")
    await db.commit()

    picks = await recommend.picks_for(
        db, wa_id="919999999999", lat=LAT, lng=LNG, craving=parse("biryani")
    )

    names = [pick.name for pick in picks]
    assert "Real Kitchen" in names
    assert "Seeded Kitchen" not in names


def test_an_unknown_distance_is_outside_the_radius():
    assert recommend._within(None) is False
    assert recommend._within(settings.platform_radius_km) is True
    assert recommend._within(settings.platform_radius_km + 0.1) is False


# ---------------------------------------------------------------- the render


def test_every_row_of_the_follow_up_carries_the_pin():
    """⚠️ THIS IS THE FEATURE, NOT A DETAIL OF IT. The bot writes nothing, so
    the only way a second question reaches it with a location attached is if
    the location went out on the first answer. Take this away and the diner is
    asked for their pin again on every craving."""
    picks = [
        recommend.Pick(
            name="Near Kitchen", distance_km=1.2, open_now=True,
            whatsapp_phone="919000000001", cuisine="Biryani",
        )
    ]

    messages = recommend.render(picks, LAT, LNG, Craving(terms=("biryani",)))

    rows = messages[1]["interactive"]["action"]["sections"][0]["rows"]
    assert rows, "the follow-up list is the stateless half of this design"
    for row in rows:
        carried = recommend.decode(row["id"])
        assert carried is not None, row
        assert carried[0] == pytest.approx(LAT, abs=1e-4)
        assert carried[1] == pytest.approx(LNG, abs=1e-4)


def test_the_radius_is_stated_and_not_implied():
    """A diner told "near you" cannot check the claim; one told "within 5 km"
    can."""
    picks = [
        recommend.Pick(
            name="Near Kitchen", distance_km=1.2, open_now=True,
            whatsapp_phone="919000000001", cuisine=None,
        )
    ]

    body = recommend.render(picks, LAT, LNG, Craving())[0]["text"]["body"]

    assert f"{settings.platform_radius_km:g} km" in body


def test_a_kitchen_without_whatsapp_is_still_named():
    """⚠️ NO LINK IS NOT NO KITCHEN. `whatsapp_phone` is nullable, and dropping
    a nearby open kitchen because a column is empty would hide it from the
    diner and from the restaurant, who would never know they were skipped."""
    picks = [
        recommend.Pick(
            name="Linkless Kitchen", distance_km=0.8, open_now=True,
            whatsapp_phone=None, cuisine=None,
        )
    ]

    body = recommend.render(picks, LAT, LNG, Craving())[0]["text"]["body"]

    assert "Linkless Kitchen" in body
    assert "wa.me" not in body


def test_an_empty_result_says_why_and_does_not_widen_the_radius():
    """⚠️ A KITCHEN 20 KM AWAY DRESSED AS A LOCAL PICK IS THE THING THE RADIUS
    RULE EXISTS TO STOP. "Nothing yet" is a sentence a diner can act on."""
    messages = recommend.render([], LAT, LNG, Craving(terms=("biryani",)))

    assert len(messages) == 1, "no picks means no follow-up list to carry a pin"
    assert f"{settings.platform_radius_km:g} km" in messages[0]["text"]["body"]


def test_a_wa_link_is_digits_only():
    assert recommend._wa_link("+91 90000 00001") == "https://wa.me/919000000001"
    assert recommend._wa_link(None) is None
    assert recommend._wa_link("") is None


# ------------------------------------------------------------ the preference


def test_a_like_reorders_and_never_drops():
    """⚠️ README §26's LINE. A constraint FILTERS — a diner who said vegetarian
    is not shown a chicken dish ranked lower — while a preference only
    reorders. Dropping a kitchen for failing to match a taste edge would hide
    the nearest open place from somebody in the mood for something else."""

    class Node:
        def __init__(self, key, label):
            self.key, self.label = key, label

    picks = [
        recommend.Pick("Pizza Place", 1.0, True, None, "Pizza"),
        recommend.Pick("Biryani House", 2.0, True, None, "Biryani"),
    ]

    ordered = recommend._prefer(picks, [Node("biryani", "Biryani")])

    assert [p.name for p in ordered] == ["Biryani House", "Pizza Place"]
    assert len(ordered) == len(picks), "a preference must never remove a kitchen"


def test_equally_matching_kitchens_keep_the_retrievals_order():
    """⚠️ THE SORT IS STABLE BECAUSE THE FAIRNESS ROTATION LIVES UPSTREAM.
    `app/discovery/market.py` rotates kitchens of equal standing so that two
    equal kitchens get equal expected top placement. A re-sort here that was
    not stable would quietly throw that away."""

    class Node:
        def __init__(self, key, label):
            self.key, self.label = key, label

    picks = [
        recommend.Pick("First Biryani", 1.0, True, None, "Biryani"),
        recommend.Pick("Second Biryani", 2.0, True, None, "Biryani"),
    ]

    ordered = recommend._prefer(picks, [Node("biryani", "Biryani")])

    assert [p.name for p in ordered] == ["First Biryani", "Second Biryani"]


def test_no_likes_changes_nothing():
    picks = [recommend.Pick("A", 1.0, True, None, None)]

    assert recommend._prefer(picks, []) == picks


# ------------------------------------------------------------- the dispatch


async def test_a_typed_craving_asks_for_a_pin_and_repeats_it_back():
    """⚠️ THE ECHO IS THE ONLY RECORD THAT SURVIVES. The pin arrives in a
    message of its own and nothing here remembers what came before it, so
    "Looking for biryani" is how the diner can see what was lost."""
    replies = await handler.replies_for(
        {"type": "text", "text": {"body": "biryani"}}, "919999999999"
    )

    assert len(replies) == 1
    interactive = replies[0]["interactive"]
    assert interactive["type"] == "location_request_message"
    assert "biryani" in interactive["body"]["text"].lower()


async def test_a_sentence_with_no_craving_in_it_greets():
    """`reply_for` documents the greeting as the fallback: a bot that says "I
    didn't understand" while holding three buttons is just being difficult."""
    replies = await handler.replies_for(
        {"type": "text", "text": {"body": "hello there"}}, "919999999999"
    )

    assert replies[0]["interactive"]["type"] == "button"


async def test_the_near_me_button_asks_for_a_pin():
    replies = await handler.replies_for(
        {
            "type": "interactive",
            "interactive": {
                "type": "button_reply",
                "button_reply": {"id": handler.NEARBY, "title": "Near me"},
            },
        },
        "919999999999",
    )

    assert replies[0]["interactive"]["type"] == "location_request_message"


async def test_the_old_buttons_still_hand_out_their_links(monkeypatch):
    """⚠️ THE RECOMMENDER WAS ADDED BESIDE THESE, NOT OVER THEM. README §65's
    two links are what this number did before and still does."""
    # Link generation needs a configured public origin; CI has no local .env.
    monkeypatch.setattr(settings, "public_base_url", "https://dine.example.test")
    for button in (handler.DISCOVER, handler.ORDERS):
        replies = await handler.replies_for(
            {
                "type": "interactive",
                "interactive": {
                    "type": "button_reply",
                    "button_reply": {"id": button, "title": "x"},
                },
            },
            "919999999999",
        )
        assert "https://dine.example.test/" in replies[0]["text"]["body"]
