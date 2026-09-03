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
