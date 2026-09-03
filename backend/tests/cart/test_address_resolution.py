"""Google, the confirmation list, and the refusal that happens before the order.

⚠️ THE RULE THIS FILE USED TO PROTECT WAS REVERSED. It read "Google is a
dependency of a nicety, not of ordering" — every failure it can have ended with
the diner's typed address stored verbatim and the order placed. NOKVO now
requires a Google-verified pick to place any order: no key configured, a
timeout, a 429, a lane it has never heard of, and a details call with no
coordinates all end the same new way — the diner is sent back to retype, and no
order is created. See README's dated entry for this reversal for the reasoning
and the risk it accepts.

The other half is the radius check, which is the payoff for having coordinates at
all: `RejectionReason.cannot_deliver` has existed since long before an address
did, describing a kitchen discovering an hour into a delivery window that it
cannot get there. Now the diner is told first, and no order row is created.

No network anywhere. `Places` is replaced by a stub, the way
`tests/chat/test_places.py` replaces the dispatcher.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.cart.service import CartService
from app.chat import navigation, render
from app.chat.address import AddressBook, delivery_distance_km, too_far
from app.chat.places import Places, Resolved, Suggestion
from app.models.order import Order

DINER = "919876543210"
TYPED = "Sai Residency, Road No 5, Banjara Hills"

# Banjara Hills, Hyderabad — and a point ~40km away in Shamshabad.
KITCHEN = (17.4126, 78.4392)
NEARBY = (17.4239, 78.4738)
FAR = (17.2403, 78.4294)


class _FakePlaces(Places):
    """Google, scripted. Records what it was asked, including the session token."""

    def __init__(self, suggestions=None, resolved=None, *, configured=True):
        self._suggestions = suggestions if suggestions is not None else []
        self._resolved = resolved
        self._configured = configured
        self.suggest_calls: list[dict] = []
        self.details_calls: list[dict] = []

    @property
    def configured(self) -> bool:
        return self._configured

    async def suggest(self, query, *, latitude, longitude, session_token):
        self.suggest_calls.append(
            {"query": query, "lat": latitude, "lng": longitude,
             "session_token": session_token}
        )
        return [] if not self._configured else list(self._suggestions)

    async def details(self, place_id, *, session_token):
        self.details_calls.append(
            {"place_id": place_id, "session_token": session_token}
        )
        return self._resolved


def _suggestion(place_id="ChIJ_test", title="Sai Residency", subtitle="Banjara Hills"):
    return Suggestion(place_id=place_id, title=title, subtitle=subtitle)


def _resolved(lat=NEARBY[0], lng=NEARBY[1], place_id="ChIJ_test"):
    return Resolved(
        place_id=place_id,
        formatted_address="Sai Residency, Rd Number 5, Banjara Hills, Hyderabad",
        latitude=lat,
        longitude=lng,
        area="Banjara Hills",
        city="Hyderabad",
        pincode="500034",
    )


async def _ready_to_ask(db, restaurant, menu):
    """A cart past the minimum, with the address question already asked."""
    await CartService(db).add_item(
        restaurant.id, DINER, menu["chicken_biryani"].id, 1, None
    )
    await navigation.CartNavigation(db).handle(restaurant, DINER, render.CHECKOUT)


def _ids(payload: dict) -> list[str]:
    action = payload.get("interactive", {}).get("action", {})
    out = [b["reply"]["id"] for b in action.get("buttons", [])]
    for section in action.get("sections", []):
        out += [row["id"] for row in section["rows"]]
    return out


def _body(payload: dict) -> str:
    interactive = payload.get("interactive")
    if interactive:
        return interactive.get("body", {}).get("text", "")
    return payload.get("text", {}).get("body", "")


# ------------------------------------------- Google is now required, always


async def test_with_no_api_key_the_diner_is_asked_to_retype(db, restaurant, menu):
    """The state this shipped in for weeks. It must not silently place orders."""
    await _ready_to_ask(db, restaurant, menu)

    replies = await navigation.AddressNavigation(db, _FakePlaces(configured=False)).typed(
        restaurant, DINER, TYPED
    )

    assert (await db.execute(select(Order))).scalars().all() == []
    assert "couldn't find that address" in _body(replies[0])


async def test_when_google_recognises_nothing_the_diner_is_asked_to_retype(
    db, restaurant, menu
):
    """A lane Google has never heard of no longer places an unverified order."""
    await _ready_to_ask(db, restaurant, menu)

    replies = await navigation.AddressNavigation(db, _FakePlaces([])).typed(
        restaurant, DINER, TYPED
    )

    assert (await db.execute(select(Order))).scalars().all() == []
    assert "couldn't find that address" in _body(replies[0])


async def test_a_details_call_that_fails_asks_the_diner_to_retype(
    db, restaurant, menu
):
    """Suggestions arrived, the diner picked one, and Google then failed.

    The worst-timed failure available — it must not end in a placed order with
    no coordinates. The diner is sent back to retype, same as an empty
    suggestion list.
    """
    places = _FakePlaces([_suggestion()], resolved=None)
    await _ready_to_ask(db, restaurant, menu)
    await navigation.AddressNavigation(db, places).typed(restaurant, DINER, TYPED)

    replies = await navigation.AddressNavigation(db, places).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_PICK}:0"
    )

    assert (await db.execute(select(Order))).scalars().all() == []
    assert "couldn't find that address" in _body(replies[0])


async def test_a_diner_who_fails_verification_can_retype_and_succeed(
    db, restaurant, menu
):
    """The retry is a loop, not a dead end.

    A failed lookup leaves `ADDRESS_STAGE` set, exactly as a too-short answer
    does (README §43) — so the diner's very next message is read as another
    address attempt, and a good one still gets them their order.
    """
    await _ready_to_ask(db, restaurant, menu)

    first = await navigation.AddressNavigation(db, _FakePlaces([])).typed(
        restaurant, DINER, "Somewhere Google has never heard of, Nowhere Nagar"
    )
    assert (await db.execute(select(Order))).scalars().all() == []
    assert "couldn't find that address" in _body(first[0])

    places = _FakePlaces([_suggestion()], resolved=_resolved())
    second = await navigation.AddressNavigation(db, places).typed(
        restaurant, DINER, TYPED
    )
    assert (await db.execute(select(Order))).scalars().all() == []  # still confirming
    ids = _ids(second[0])
    assert f"{render.ADDR}:{render.ADDR_PICK}:0" in ids

    await navigation.AddressNavigation(db, places).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_PICK}:0"
    )
    order = (await db.execute(select(Order))).scalars().one()
    assert (order.delivery_lat, order.delivery_lng) == NEARBY


# ------------------------------------------------------------ confirming


async def test_candidates_are_offered_rather_than_auto_picked(
    db, restaurant, menu
):
    """A tap is cheap. Food at the wrong address is not.

    Even one confident-looking match is confirmed rather than assumed.
    """
    places = _FakePlaces([_suggestion(), _suggestion("ChIJ_other", "Sai Towers")])
    await _ready_to_ask(db, restaurant, menu)

    replies = await navigation.AddressNavigation(db, places).typed(
        restaurant, DINER, TYPED
    )

    assert (await db.execute(select(Order))).scalars().all() == []
    ids = _ids(replies[0])
    assert f"{render.ADDR}:{render.ADDR_PICK}:0" in ids
    assert f"{render.ADDR}:{render.ADDR_PICK}:1" in ids
    # No escape row any more — every order must carry a verified pick.
    assert f"{render.ADDR}:{render.ADDR_PICK}:{render.ADDR_RAW}" not in ids


async def test_the_search_is_biased_towards_the_kitchen(db, restaurant, menu):
    """"MG Road" means theirs, not the one 600km away."""
    restaurant.latitude, restaurant.longitude = KITCHEN
    await db.commit()
    places = _FakePlaces([_suggestion()])
    await _ready_to_ask(db, restaurant, menu)

    await navigation.AddressNavigation(db, places).typed(restaurant, DINER, TYPED)

    assert places.suggest_calls[0]["lat"] == KITCHEN[0]
    assert places.suggest_calls[0]["lng"] == KITCHEN[1]


async def test_one_billing_session_covers_the_search_and_the_details_call(
    db, restaurant, menu
):
    """THE COST BUG NO OTHER TEST WOULD CATCH.

    Google bills autocomplete calls plus the details call that closes them as a
    single session — but only when they share a token. Get it wrong and the
    results are identical and the bill is not.
    """
    places = _FakePlaces([_suggestion()], resolved=_resolved())
    await _ready_to_ask(db, restaurant, menu)
    await navigation.AddressNavigation(db, places).typed(restaurant, DINER, TYPED)

    await navigation.AddressNavigation(db, places).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_PICK}:0"
    )

    assert places.suggest_calls[0]["session_token"]
    assert (
        places.details_calls[0]["session_token"]
        == places.suggest_calls[0]["session_token"]
    )


async def test_picking_a_suggestion_stores_the_coordinates_and_the_parts(
    db, restaurant, menu
):
    places = _FakePlaces([_suggestion()], resolved=_resolved())
    await _ready_to_ask(db, restaurant, menu)
    await navigation.AddressNavigation(db, places).typed(restaurant, DINER, TYPED)

    await navigation.AddressNavigation(db, places).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_PICK}:0"
    )

    order = (await db.execute(select(Order))).scalars().one()
    assert (order.delivery_lat, order.delivery_lng) == NEARBY
    assert order.delivery_address["city"] == "Hyderabad"
    assert order.delivery_address["pincode"] == "500034"

    saved = (await AddressBook(db).saved(restaurant.id, DINER))[0]
    # The diner's own words remain the address; Google's line sits beside it.
    assert saved.raw == TYPED
    assert saved.formatted_address.startswith("Sai Residency")
    assert saved.google_place_id == "ChIJ_test"


async def test_the_old_raw_option_id_is_no_longer_a_valid_resolution(
    db, restaurant, menu
):
    """`addr:pick:raw` is not offered any more (see the test above), but a tap
    on a list message sent before this deploy can still arrive carrying it —
    and it must not place an unverified order. No Details call either: an
    unresolved choice never spends the billing session on Google."""
    places = _FakePlaces([_suggestion()], resolved=_resolved())
    await _ready_to_ask(db, restaurant, menu)
    await navigation.AddressNavigation(db, places).typed(restaurant, DINER, TYPED)

    replies = await navigation.AddressNavigation(db, places).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_PICK}:{render.ADDR_RAW}"
    )

    assert (await db.execute(select(Order))).scalars().all() == []
    assert places.details_calls == []
    assert "couldn't find that address" in _body(replies[0])


async def test_double_tapping_the_confirmation_list_orders_once(
    db, restaurant, menu
):
    places = _FakePlaces([_suggestion()], resolved=_resolved())
    await _ready_to_ask(db, restaurant, menu)
    await navigation.AddressNavigation(db, places).typed(restaurant, DINER, TYPED)
    tap = f"{render.ADDR}:{render.ADDR_PICK}:0"

    await navigation.AddressNavigation(db, places).handle(restaurant, DINER, tap)
    await navigation.AddressNavigation(db, places).handle(restaurant, DINER, tap)

    assert len((await db.execute(select(Order))).scalars().all()) == 1


# ------------------------------------------------------------- the radius


@pytest.mark.parametrize(
    "radius,address_point,refused",
    [
        (8.0, NEARBY, False),      # ~4km away, inside
        (8.0, FAR, True),          # ~19km away, outside
        (None, FAR, False),        # no radius set — every existing restaurant
        (0, FAR, False),           # zero is "unset", not "deliver nowhere"
    ],
)
def test_the_radius_refuses_only_when_it_can(radius, address_point, refused):
    kitchen = type("R", (), {
        "latitude": KITCHEN[0], "longitude": KITCHEN[1],
        "delivery_radius_km": radius,
    })()
    address = type("A", (), {
        "latitude": address_point[0], "longitude": address_point[1],
    })()

    assert (too_far(kitchen, address) is not None) is refused


def test_a_missing_coordinate_never_becomes_a_refusal():
    """THE FAILURE THIS CHECK COULD ITSELF CAUSE.

    "We have not geocoded you yet" must not turn into "we do not deliver to
    you". An address with no coordinates skips the check.
    """
    kitchen = type("R", (), {
        "latitude": KITCHEN[0], "longitude": KITCHEN[1], "delivery_radius_km": 1.0,
    })()
    ungeocoded = type("A", (), {"latitude": None, "longitude": None})()
    unplaced_kitchen = type("R", (), {
        "latitude": None, "longitude": None, "delivery_radius_km": 1.0,
    })()
    somewhere = type("A", (), {"latitude": FAR[0], "longitude": FAR[1]})()

    assert too_far(kitchen, ungeocoded) is None
    assert too_far(unplaced_kitchen, somewhere) is None
    assert delivery_distance_km(unplaced_kitchen, somewhere) is None


async def test_an_address_outside_the_radius_creates_no_order(
    db, restaurant, menu
):
    """Told before they wait, not after — and the cart survives."""
    restaurant.latitude, restaurant.longitude = KITCHEN
    restaurant.delivery_radius_km = 8.0
    await db.commit()

    places = _FakePlaces([_suggestion()], resolved=_resolved(*FAR))
    await _ready_to_ask(db, restaurant, menu)
    await navigation.AddressNavigation(db, places).typed(restaurant, DINER, TYPED)

    replies = await navigation.AddressNavigation(db, places).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_PICK}:0"
    )

    assert (await db.execute(select(Order))).scalars().all() == []
    body = _body(replies[0])
    # Both numbers, so the diner can act on it rather than argue with it.
    assert "km" in body and "8" in body
    assert f"{render.ADDR}:{render.ADDR_NEW}" in _ids(replies[0])
    # The cart is untouched.
    cart = await CartService(db).get_cart(restaurant.id, DINER)
    assert cart is not None and cart.items


async def test_a_saved_address_is_checked_against_the_radius_too(
    db, restaurant, menu
):
    """The gate is on `place`, so every route through it is covered — the flow,
    the saved-address tap, a typed address and a Google pick alike."""
    restaurant.latitude, restaurant.longitude = KITCHEN
    restaurant.delivery_radius_km = 8.0
    far_away = await AddressBook(db).remember(
        restaurant.id, DINER, "Somewhere in Shamshabad"
    )
    far_away.latitude, far_away.longitude = FAR
    await db.commit()
    await _ready_to_ask(db, restaurant, menu)

    await navigation.AddressNavigation(db, _FakePlaces()).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_USE}:{far_away.id}"
    )

    assert (await db.execute(select(Order))).scalars().all() == []


# ------------------------------------------------------- geocoding a legacy row


async def test_an_address_saved_before_google_gets_its_coordinates_filled_in(
    db, restaurant, menu
):
    """A diner who has been ordering for months should start being radius-checked
    without having to retype anything."""
    legacy = await AddressBook(db).remember(restaurant.id, DINER, TYPED)
    assert legacy.latitude is None

    places = _FakePlaces([_suggestion()], resolved=_resolved())
    await _ready_to_ask(db, restaurant, menu)
    await navigation.AddressNavigation(db, places).typed(restaurant, DINER, TYPED)
    await navigation.AddressNavigation(db, places).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_PICK}:0"
    )

    saved = await AddressBook(db).saved(restaurant.id, DINER)
    assert len(saved) == 1  # updated, not duplicated
    assert saved[0].latitude == NEARBY[0]
