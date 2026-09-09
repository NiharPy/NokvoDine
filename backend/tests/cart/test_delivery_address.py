"""Where the food goes — asked once, remembered, and changeable.

THE GAP THIS CLOSES. Until 2026-08-29 an order carried no delivery address at
all, and `CartNavigation` — the entire tap-to-checkout path — had no tests. Both
facts are in this file: the address behaviour is asserted, and so is the
checkout behaviour that was only ever exercised by hand.

The three requirements, in the order they are tested below:

    taken once      a diner with no address on file is asked for one
    remembered      the next order offers it back instead of asking again
    changeable      and always offers a way to send it somewhere else

The third is the one that gets dropped. An address book with no escape hatch is
a diner permanently delivering to the office because that is where they were the
first time they ordered.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.cart.service import CartService
from app.chat import navigation, render
from app.chat.address import AddressBook, looks_like_an_address, normalise
from app.chat.places import Places, Resolved, Suggestion
from app.models.address import DinerAddress
from app.models.order import Order

DINER = "919876543210"
STRANGER = "919000000001"

HOME = "Flat 402, Sai Residency, Road No 5, Banjara Hills"
OFFICE = "3rd floor, Cyber Towers, Hitec City"


class _ResolvingPlaces(Places):
    """A Google that always recognises the address — this file is about the
    address book and the order snapshot, not about Google's own failure
    modes (see `tests/cart/test_address_resolution.py` for those), so every
    test here that places an order needs a pick to succeed on the first try.
    """

    def __init__(self) -> None:  # no api key needed, `configured` is hardcoded
        pass

    @property
    def configured(self) -> bool:
        return True

    async def suggest(self, query, *, latitude, longitude, session_token):
        return [Suggestion(place_id="ChIJ_test", title=query, subtitle="")]

    async def details(self, place_id, *, session_token):
        return Resolved(
            place_id=place_id,
            formatted_address="Sai Residency, Rd Number 5, Banjara Hills",
            latitude=17.4239,
            longitude=78.4738,
        )


async def _typed_and_confirmed(nav: navigation.AddressNavigation, restaurant, diner_wa_id, text):
    """`.typed()` followed by tapping the one suggestion it offers — the two
    turns a real conversation takes now that a verified pick is required."""
    await nav.typed(restaurant, diner_wa_id, text)
    return await nav.handle(
        restaurant, diner_wa_id, f"{render.ADDR}:{render.ADDR_PICK}:0"
    )


async def _fill_cart(db, restaurant, menu, *, item="chicken_biryani", qty=1):
    """A cart over the ₹200 minimum, so checkout is actually reachable."""
    await CartService(db).add_item(restaurant.id, DINER, menu[item].id, qty, None)


def _ids(payload: dict) -> list[str]:
    """Every tappable id in a reply, buttons or list rows alike."""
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


# --------------------------------------------------------------- the floor


@pytest.mark.parametrize(
    "written,ok",
    [
        (HOME, True),
        ("Behind the Ganesh temple, Kondapur", True),  # no digits, still real
        # What a diner actually sends when they answer the question
        # conversationally. Storing any of these poisons the picker forever.
        ("yes", False),
        ("ok", False),
        ("home", False),
        ("", False),
        (None, False),
    ],
)
def test_only_something_address_shaped_is_stored(written, ok):
    assert looks_like_an_address(written) is ok


def test_the_same_address_written_twice_is_one_address():
    """Case and spacing are not a new place to deliver to."""
    assert normalise("  Flat 402,   SAI Residency ") == normalise(
        "flat 402, sai residency"
    )


# -------------------------------------------------------------- the book


async def test_saved_addresses_are_scoped_to_one_restaurant(
    db, restaurant, other_restaurant
):
    """A diner's address at one kitchen is not visible to another.

    `diner_addresses` is the one table that could plausibly have been hung off
    `diners`, which has no `restaurant_id` at all. This is the test that says
    it was not.
    """
    book = AddressBook(db)
    await book.remember(restaurant.id, DINER, HOME)

    assert [a.raw for a in await book.saved(restaurant.id, DINER)] == [HOME]
    assert await book.saved(other_restaurant.id, DINER) == []


async def test_one_diner_cannot_fetch_anothers_address(db, restaurant):
    """The id arrives off a button, which means it arrives from outside."""
    book = AddressBook(db)
    mine = await book.remember(restaurant.id, DINER, HOME)

    assert await book.get(restaurant.id, DINER, mine.id) is not None
    assert await book.get(restaurant.id, STRANGER, mine.id) is None


async def test_typing_the_same_address_again_does_not_duplicate_it(db, restaurant):
    book = AddressBook(db)
    first = await book.remember(restaurant.id, DINER, HOME)
    again = await book.remember(restaurant.id, DINER, "  flat 402, SAI RESIDENCY, "
                                                      "road no 5, banjara hills ")

    assert again.id == first.id
    assert len(await book.saved(restaurant.id, DINER)) == 1


async def test_the_most_recently_used_address_comes_first(db, restaurant):
    """A diner who alternates between home and the office."""
    book = AddressBook(db)
    home = await book.remember(restaurant.id, DINER, HOME)
    await book.remember(restaurant.id, DINER, OFFICE)

    assert [a.raw for a in await book.saved(restaurant.id, DINER)][0] == OFFICE

    await book.touch(home)
    assert [a.raw for a in await book.saved(restaurant.id, DINER)][0] == HOME


async def test_forgetting_an_address_hides_it_without_deleting_it(db, restaurant):
    book = AddressBook(db)
    home = await book.remember(restaurant.id, DINER, HOME)

    assert await book.forget(restaurant.id, DINER, home.id) is True
    await db.commit()

    assert await book.saved(restaurant.id, DINER) == []
    # Still on disk, because an order points at it.
    assert (await db.get(DinerAddress, home.id)) is not None


# ------------------------------------------------------------- being asked


async def test_checkout_asks_a_new_diner_where_to_deliver(db, restaurant, menu):
    await _fill_cart(db, restaurant, menu)

    replies = await navigation.CartNavigation(db).handle(
        restaurant, DINER, render.CHECKOUT
    )

    assert len(replies) == 1
    assert "deliver" in _body(replies[0]).lower()
    # Nothing was ordered by asking.
    assert (await db.execute(select(Order))).scalars().all() == []
    # And the next thing they type will be read as an address.
    assert await navigation.awaiting_address(db, restaurant.id, DINER) is True


async def test_one_saved_address_is_offered_back_with_a_way_out(
    db, restaurant, menu
):
    """Remembered — and still changeable. Both halves in one reply."""
    await AddressBook(db).remember(restaurant.id, DINER, HOME)
    await _fill_cart(db, restaurant, menu)

    replies = await navigation.CartNavigation(db).handle(
        restaurant, DINER, render.CHECKOUT
    )

    ids = _ids(replies[0])
    assert any(i.startswith(f"{render.ADDR}:{render.ADDR_USE}:") for i in ids)
    assert f"{render.ADDR}:{render.ADDR_NEW}" in ids


async def test_several_saved_addresses_become_a_list_that_still_escapes(
    db, restaurant, menu
):
    book = AddressBook(db)
    for raw in (HOME, OFFICE, "12 Church Street, Secunderabad"):
        await book.remember(restaurant.id, DINER, raw)
    await _fill_cart(db, restaurant, menu)

    replies = await navigation.CartNavigation(db).handle(
        restaurant, DINER, render.CHECKOUT
    )

    ids = _ids(replies[0])
    assert replies[0]["interactive"]["type"] == "list"
    assert len([i for i in ids if i.startswith(f"{render.ADDR}:{render.ADDR_USE}")]) == 3
    assert f"{render.ADDR}:{render.ADDR_NEW}" in ids


async def test_an_empty_cart_is_never_asked_for_an_address(db, restaurant, menu):
    """Asking where to send nothing is worse than saying the cart is empty."""
    replies = await navigation.CartNavigation(db).handle(
        restaurant, DINER, render.CHECKOUT
    )

    assert "empty" in _body(replies[0]).lower()
    assert await navigation.awaiting_address(db, restaurant.id, DINER) is False


async def test_a_cart_below_the_minimum_is_never_asked_for_an_address(
    db, restaurant, menu
):
    # ₹60 naan against a ₹200 minimum.
    await _fill_cart(db, restaurant, menu, item="butter_naan")

    replies = await navigation.CartNavigation(db).handle(
        restaurant, DINER, render.CHECKOUT
    )

    assert "short" in _body(replies[0]).lower()
    assert await navigation.awaiting_address(db, restaurant.id, DINER) is False


# ------------------------------------------------------------- answering


async def test_a_typed_address_places_the_order_and_is_remembered(
    db, restaurant, menu
):
    """The whole requirement, end to end, in one test.

    Two turns now, not one: a Google-verified pick is required to place any
    order (see the dated README entry reversing README §45), so typing the
    address confirms a candidate before it becomes an order.
    """
    await _fill_cart(db, restaurant, menu)
    await navigation.CartNavigation(db).handle(restaurant, DINER, render.CHECKOUT)

    nav = navigation.AddressNavigation(db, _ResolvingPlaces())
    replies = await _typed_and_confirmed(nav, restaurant, DINER, HOME)

    order = (await db.execute(select(Order))).scalars().one()
    assert order.delivery_address_text == HOME
    assert order.diner_address_id is not None
    # Geocoded — a placed order can no longer lack coordinates, because
    # `Places.details` itself treats "no location" as no answer.
    assert order.delivery_lat == 17.4239
    assert order.code in _body(replies[0])
    # Remembered for next time, and the stage is released.
    assert len(await AddressBook(db).saved(restaurant.id, DINER)) == 1
    assert await navigation.awaiting_address(db, restaurant.id, DINER) is False


async def test_a_short_answer_is_asked_again_rather_than_stored(
    db, restaurant, menu
):
    await _fill_cart(db, restaurant, menu)
    await navigation.CartNavigation(db).handle(restaurant, DINER, render.CHECKOUT)

    replies = await navigation.AddressNavigation(db).typed(restaurant, DINER, "home")

    assert (await db.execute(select(Order))).scalars().all() == []
    assert await AddressBook(db).saved(restaurant.id, DINER) == []
    assert "flat" in _body(replies[0]).lower()
    # STILL WAITING. Dropping the stage here would send their second attempt
    # to the classifier.
    assert await navigation.awaiting_address(db, restaurant.id, DINER) is True


async def test_tapping_a_saved_address_places_the_order(db, restaurant, menu):
    home = await AddressBook(db).remember(restaurant.id, DINER, HOME)
    await _fill_cart(db, restaurant, menu)
    await navigation.CartNavigation(db).handle(restaurant, DINER, render.CHECKOUT)

    await navigation.AddressNavigation(db).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_USE}:{home.id}"
    )

    order = (await db.execute(select(Order))).scalars().one()
    assert order.delivery_address_text == HOME
    assert order.diner_address_id == home.id


async def test_somewhere_else_asks_rather_than_reusing(db, restaurant, menu):
    await AddressBook(db).remember(restaurant.id, DINER, HOME)
    await _fill_cart(db, restaurant, menu)
    await navigation.CartNavigation(db).handle(restaurant, DINER, render.CHECKOUT)

    replies = await navigation.AddressNavigation(db).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_NEW}"
    )

    assert (await db.execute(select(Order))).scalars().all() == []
    assert "deliver" in _body(replies[0]).lower()
    assert await navigation.awaiting_address(db, restaurant.id, DINER) is True


async def test_tapping_another_diners_address_orders_nothing(db, restaurant, menu):
    """THE TENANCY TEST. An id is a guessable integer.

    A diner who taps — or forges — `addr:use:<someone else's id>` must not get
    another person's home address written onto their order, and must not have
    their order silently sent there.
    """
    theirs = await AddressBook(db).remember(restaurant.id, STRANGER, OFFICE)
    await _fill_cart(db, restaurant, menu)
    await navigation.CartNavigation(db).handle(restaurant, DINER, render.CHECKOUT)

    replies = await navigation.AddressNavigation(db).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_USE}:{theirs.id}"
    )

    assert (await db.execute(select(Order))).scalars().all() == []
    assert "deliver" in _body(replies[0]).lower()


# ------------------------------------------------------------ the snapshot


async def test_deleting_an_address_does_not_rewrite_a_past_order(
    db, restaurant, menu
):
    """The reason `orders` carries its own copy.

    Same principle as `OrderItem.name` and `price_paise`: history is what was
    true when it happened, not what the address book says today.
    """
    await _fill_cart(db, restaurant, menu)
    await navigation.CartNavigation(db).handle(restaurant, DINER, render.CHECKOUT)
    nav = navigation.AddressNavigation(db, _ResolvingPlaces())
    await _typed_and_confirmed(nav, restaurant, DINER, HOME)

    order = (await db.execute(select(Order))).scalars().one()
    saved = (await AddressBook(db).saved(restaurant.id, DINER))[0]

    # The diner moves house and edits the entry, then removes it entirely.
    saved.raw = "somewhere else entirely"
    await AddressBook(db).forget(restaurant.id, DINER, saved.id)
    await db.commit()

    await db.refresh(order)
    assert order.delivery_address_text == HOME


# ============ what a failed Google lookup used to cost ============


async def test_a_failed_lookup_keeps_the_flat_number_and_the_save_choice(
    db, restaurant, monkeypatch
):
    """⚠️ ONE FAILED LOOKUP SILENTLY UNTICKED THE DINER'S CHOICE — the wrong way.

    `from_text` cleared `pending_flow` on an empty result, and the retry comes
    back through `typed()`, which called `from_text` with `house=None,
    landmark=None, save=True`. So the flat number typed into the Flow was
    thrown away, and "Save this address for next time" — deliberately unticked
    — came back ON.

    A convenience may fail open. A consent may not.
    """
    from app.chat import navigation

    calls: list[dict] = []

    async def suggest(self, restaurant_, typed, **kwargs):
        calls.append({"typed": typed})
        return []

    monkeypatch.setattr(navigation.AddressResolver, "suggest", suggest)
    nav = navigation.AddressNavigation(db)

    # First attempt, from the Flow: a flat number, a landmark, save UNTICKED.
    await nav.from_text(
        restaurant, DINER, "somewhere google cannot find",
        house="402", landmark="near the temple", save=False,
    )

    # The diner retypes. This is the path that used to reset everything.
    seen: list[dict] = []

    async def from_text(self, restaurant_, wa_id, typed, **kwargs):
        seen.append(kwargs)
        return []

    monkeypatch.setattr(navigation.AddressNavigation, "from_text", from_text)
    await nav.typed(restaurant, DINER, "Flat 402, Sai Residency, Road No 5")

    assert seen, "the retry went through from_text"
    carried = seen[0]
    assert carried["house"] == "402", "the flat number survived"
    assert carried["landmark"] == "near the temple", "the landmark survived"
    assert carried["save"] is False, "⚠️ the consent choice was NOT flipped back on"


async def test_a_first_attempt_still_defaults_save_on(db, restaurant, monkeypatch):
    """The control: with nothing carried, the Flow's own default applies."""
    from app.chat import navigation

    seen: list[dict] = []

    async def from_text(self, restaurant_, wa_id, typed, **kwargs):
        seen.append(kwargs)
        return []

    monkeypatch.setattr(navigation.AddressNavigation, "from_text", from_text)
    await navigation.AddressNavigation(db).typed(
        restaurant, DINER, "Flat 402, Sai Residency, Road No 5"
    )

    assert seen[0]["save"] is True
    assert seen[0]["house"] is None


# ============ saved addresses and the verification rule ============


async def test_an_ungeocoded_saved_address_is_verified_before_ordering(
    db, restaurant, menu, monkeypatch
):
    """⚠️ README §75 REQUIRES A VERIFIED PICK, AND SAVED ROWS NEVER OBEYED IT.

    Verification was enforced only where an address is FIRST typed.
    `addr:use:<id>` went straight to `place()`, and `too_far` answers "deliver
    it" when coordinates are missing — so every row saved before the rule kept
    ordering to an address nobody had checked, outside any radius.
    """
    from app.chat import navigation
    from app.chat.places import Suggestion

    monkeypatch.setattr(
        navigation.AddressResolver, "configured", property(lambda self: True)
    )
    asked: list[str] = []

    async def suggest(self, restaurant_, typed, **kwargs):
        asked.append(typed)
        return [Suggestion(place_id="p1", title="Home", subtitle="Road 5")]

    monkeypatch.setattr(navigation.AddressResolver, "suggest", suggest)

    address = await AddressBook(db).remember(restaurant.id, DINER, HOME)
    assert address.latitude is None, "the row predates geocoding"

    replies = await navigation.AddressNavigation(db).use_saved(
        restaurant, DINER, address
    )

    assert asked == [HOME], "it went to Google before it could order"
    assert replies, "the diner is asked to confirm, not refused"


async def test_an_ungeocoded_saved_address_still_orders_with_no_places_key(
    db, restaurant, menu, monkeypatch
):
    """⚠️ THE HALF THAT MATTERS MORE, AND THE FIRST FIX GOT IT WRONG.

    An ungeocoded row is the NORMAL state on a deployment with no Places key —
    README §75's "Not done" says production is exactly that. Verifying there
    sends every saved address into `suggest()`, gets `[]`, and answers "I
    couldn't find that address on the map" forever. A missing dependency must
    never become a restaurant that cannot take orders.
    """
    from app.chat import navigation

    monkeypatch.setattr(
        navigation.AddressResolver, "configured", property(lambda self: False)
    )

    async def suggest(self, restaurant_, typed, **kwargs):
        pytest.fail("must not call Google when there is no key")

    monkeypatch.setattr(navigation.AddressResolver, "suggest", suggest)

    placed: list = []

    async def place(self, restaurant_, wa_id, address, **kwargs):
        placed.append(address)
        return []

    monkeypatch.setattr(navigation.CartNavigation, "place", place)

    address = await AddressBook(db).remember(restaurant.id, DINER, HOME)
    await navigation.AddressNavigation(db).use_saved(restaurant, DINER, address)

    assert placed, "the order still goes through"


# ============ one place, however it was spelled ============


async def test_two_spellings_of_one_place_are_one_row(db, restaurant, monkeypatch):
    """⚠️ THE PICKER SHOWED THE SAME PLACE TWICE.

    Dedup was `raw` alone, so "Sai Residency Rd 5" and "sai residency, road no
    5" became two rows — two identical-looking choices, and the diner picking
    the older one gets the flat number they later corrected. `google_place_id`
    is Google's answer to "is this the same place", which is the question.
    """
    from types import SimpleNamespace

    book = AddressBook(db)
    resolved = SimpleNamespace(
        place_id="ChIJ-same-place", formatted_address="Sai Residency, Road No 5",
        latitude=17.4, longitude=78.4, area=None, city=None, state=None, pincode=None,
    )

    first = await book.remember(
        restaurant.id, DINER, "Sai Residency Rd 5", resolved=resolved, house_number="4",
    )
    await db.commit()
    second = await book.remember(
        restaurant.id, DINER, "sai residency, road no 5", resolved=resolved,
        landmark="near the park",
    )
    await db.commit()

    assert second.id == first.id, "the same place is one row"
    saved = await book.saved(restaurant.id, DINER)
    assert len(saved) == 1
    assert saved[0].house_number == "4", "the earlier detail survived"
    assert saved[0].landmark == "near the park", "and the later one was merged in"


async def test_different_places_stay_different_rows(db, restaurant):
    """The control: dedup must not collapse two genuinely different addresses."""
    from types import SimpleNamespace

    book = AddressBook(db)

    def place(pid):
        return SimpleNamespace(
            place_id=pid, formatted_address=pid, latitude=17.4, longitude=78.4,
            area=None, city=None, state=None, pincode=None,
        )

    await book.remember(restaurant.id, DINER, "Home street", resolved=place("p-home"))
    await db.commit()
    await book.remember(restaurant.id, DINER, "Office road", resolved=place("p-office"))
    await db.commit()

    assert len(await book.saved(restaurant.id, DINER)) == 2


# ============ "home", and only when it can only mean one thing ============


async def test_home_resolves_when_there_is_exactly_one_address(
    db, restaurant, monkeypatch
):
    """⚠️ `normalise(a.label)` CAN NEVER MATCH IT. Nothing in this application
    writes `label`, so that arm is dead on every row. "home" resolves against
    the address book instead — but only when the book holds one address."""
    from app.chat import navigation
    from app.models.address import DinerAddress

    db.add(DinerAddress(
        restaurant_id=restaurant.id, diner_wa_id=DINER, raw=HOME,
        latitude=17.4, longitude=78.4,
    ))
    await db.commit()

    used = []

    async def use_saved(self, restaurant_, wa_id, address):
        used.append(address.raw)
        return []

    monkeypatch.setattr(navigation.AddressNavigation, "use_saved", use_saved)
    await navigation.AddressNavigation(db).typed(restaurant, DINER, "home")

    assert used == [HOME]


async def test_home_is_not_guessed_when_there_are_two_addresses(
    db, restaurant, monkeypatch
):
    """⚠️ A DINER WITH A HOME AND AN OFFICE WHO TYPES "home" AND IS SENT THE
    OFFICE has been given a wrong answer confidently, which is worse than being
    asked. It stays unresolved on purpose."""
    from app.chat import navigation
    from app.models.address import DinerAddress

    for raw in (HOME, "Office, HITEC City"):
        db.add(DinerAddress(
            restaurant_id=restaurant.id, diner_wa_id=DINER, raw=raw,
            latitude=17.4, longitude=78.4,
        ))
    await db.commit()

    async def use_saved(self, *args, **kwargs):
        pytest.fail("must not guess which one they meant")

    async def suggest(self, restaurant_, typed, **kwargs):
        return []

    monkeypatch.setattr(navigation.AddressNavigation, "use_saved", use_saved)
    monkeypatch.setattr(navigation.AddressResolver, "suggest", suggest)

    replies = await navigation.AddressNavigation(db).typed(restaurant, DINER, "home")

    assert replies, "they are asked rather than sent somewhere"
