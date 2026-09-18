"""What the diner is billed for delivery, and when they get a say in it.

THE ONE RULE, AND IT IS ASYMMETRIC ON PURPOSE: a diner is never billed more
than the number they last saw without saying yes to it. Billed LESS needs no
permission, and interrupting somebody to tell them they are paying less is
worse service, not better.

    no quote            flat fee, order placed, diner never re-asked
    quoted <= shown     the quote, silently
    quoted >  shown     one confirmation, then the quote

⚠️ AND `calculate_totals` IS STILL THE ONLY PLACE A BILL IS PRODUCED. The quote
is handed to it as an argument; nothing on this path adds anything up itself.
That is the §5 invariant, and the tests below check the arithmetic on the order
row rather than trusting that.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.cart.service import CartService
from app.chat import navigation, render
from app.chat.address import AddressBook
from app.delivery import registry
from app.delivery.fake import FakeCourier
from app.models.delivery import CourierAccount, CourierProvider
from app.models.messaging import DinerSession
from app.models.order import Order

DINER = "919876543210"
STRANGER = "919000000001"

HOME = "Flat 402, Sai Residency, Road No 5, Banjara Hills"
OFFICE = "3rd floor, Cyber Towers, Hitec City"

# Banjara Hills to a door 3.5 km away. Real coordinates, so `FakeCourier`
# prices off the map rather than off a stub — the fee below is derived, not
# asserted into existence.
KITCHEN_LAT, KITCHEN_LNG = 17.4126, 78.4392
DOOR_LAT, DOOR_LNG = 17.4239, 78.4738


async def _fill_cart(db, restaurant, menu, *, qty=1):
    await CartService(db).add_item(
        restaurant.id, DINER, menu["chicken_biryani"].id, qty, None
    )


def _body(payload: dict) -> str:
    interactive = payload.get("interactive")
    if interactive:
        return interactive.get("body", {}).get("text", "")
    return payload.get("text", {}).get("body", "")


def _ids(payload: dict) -> list[str]:
    action = payload.get("interactive", {}).get("action", {})
    return [b["reply"]["id"] for b in action.get("buttons", [])]


async def _located(db, restaurant):
    """Give the kitchen coordinates. Without them nothing can be quoted."""
    restaurant.latitude = KITCHEN_LAT
    restaurant.longitude = KITCHEN_LNG
    await db.commit()


async def _home(db, restaurant, *, diner=DINER, raw=HOME):
    """A saved address a courier can actually price a journey to."""
    address = await AddressBook(db).remember(restaurant.id, diner, raw)
    address.latitude = DOOR_LAT
    address.longitude = DOOR_LNG
    await db.commit()
    return address


async def _courier(db, restaurant, monkeypatch, *, fee_paise):
    """An enabled account, and a fake that quotes exactly this."""
    # ⚠️ THE MODE SWITCH IS PART OF "HAS A COURIER" SINCE README §145.
    # `self_delivery` defaults true now, and both `_price_delivery` and
    # `quotable()` check it BEFORE they look for an account — so an account
    # alone no longer puts a restaurant on the quoting path. This state cannot
    # be reached through the API any more; it is written directly because the
    # quoting machinery it exercises is retained, not deleted (README §73).
    restaurant.self_delivery = False
    db.add(
        CourierAccount(
            restaurant_id=restaurant.id,
            provider=CourierProvider.fake,
            enabled=True,
        )
    )
    await db.commit()
    courier = FakeCourier(fee_paise=fee_paise)
    monkeypatch.setattr(registry, "build_courier", lambda account: courier)
    return courier


async def _checkout(db, restaurant, menu):
    await _fill_cart(db, restaurant, menu)
    await navigation.CartNavigation(db).handle(restaurant, DINER, render.CHECKOUT)


async def _use(db, restaurant, address):
    return await navigation.AddressNavigation(db).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_USE}:{address.id}"
    )


async def _order(db) -> Order:
    return (await db.execute(select(Order))).scalars().one()


async def _session(db, restaurant):
    return (
        await db.execute(
            select(DinerSession).where(
                DinerSession.restaurant_id == restaurant.id,
                DinerSession.diner_wa_id == DINER,
            )
        )
    ).scalar_one()


# ------------------------------------------------- the kitchen's own rate
#
# ⚠️ TODAY'S PATH, FOR EVERY RESTAURANT ON THE PLATFORM (README §145/§146). No
# courier account exists and none would be asked anyway: the kitchen carries
# the food and bills `self_delivery_per_km_paise` × the kilometres to the door.
# The tests here are the arithmetic and the one confirmation it triggers.


async def test_the_kitchen_bills_its_rate_times_the_distance(db, restaurant, menu):
    """₹10/km over 3.9 km is ₹39, and the ONLY place that sum happens is
    `calculate_totals` — the order row is checked rather than the call."""
    await _located(db, restaurant)
    address = await _home(db, restaurant)
    await _checkout(db, restaurant, menu)

    replies = await _use(db, restaurant, address)

    # ⚠️ ASKED FIRST, BECAUSE THE CART SHOWED A RATE AND NOT A NUMBER. This is
    # the one confirmation per-kilometre pricing adds, and it names the
    # arithmetic instead of a gap against a figure nobody was ever shown.
    assert (await db.execute(select(Order))).scalars().all() == []
    body = _body(replies[0])
    assert "₹39" in body and "3.9 km" in body and "₹10/km" in body
    assert f"{render.ADDR}:{render.ADDR_FEE_OK}" in _ids(replies[0])

    await navigation.AddressNavigation(db).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_FEE_OK}"
    )

    order = await _order(db)
    assert order.delivery_paise == 3900
    assert order.total_paise == order.subtotal_paise + order.tax_paise + 3900 + order.service_paise


async def test_a_different_rate_bills_a_different_amount(db, restaurant, menu):
    """⚠️ THE SAME JOURNEY AT HALF THE RATE, so a test cannot pass because ₹39
    happens to be what the old flat fee was too. The distance is fixed by the
    fixture's coordinates; only the kitchen's own number moves."""
    await _located(db, restaurant)
    restaurant.self_delivery_per_km_paise = 500
    await db.commit()
    address = await _home(db, restaurant)
    await _checkout(db, restaurant, menu)

    await _use(db, restaurant, address)
    await navigation.AddressNavigation(db).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_FEE_OK}"
    )

    assert (await _order(db)).delivery_paise == 1950


async def test_an_address_with_no_coordinates_is_not_charged_a_distance(
    db, restaurant, menu
):
    """⚠️ NOT PRICEABLE IS NOT ZERO KILOMETRES, AND IT IS NOT A REFUSAL EITHER.

    With no Places key nothing is geocoded, which is the deployment state
    `app/chat/places.py` insists must still take orders. There is no distance,
    so there is no charge and nothing to confirm — the order goes through with
    no delivery line rather than at an invented one.
    """
    await _located(db, restaurant)
    address = await AddressBook(db).remember(restaurant.id, DINER, HOME)
    await _checkout(db, restaurant, menu)

    replies = await _use(db, restaurant, address)

    order = await _order(db)
    assert order.delivery_paise == 0
    assert order.code in _body(replies[0])


async def test_a_kitchen_that_never_set_a_rate_charges_nothing(db, restaurant, menu):
    """NULL means "never configured" and bills nobody. The console is what asks
    — see `app/api/admin.py`, which stopped seeding a rate on anyone's behalf."""
    await _located(db, restaurant)
    restaurant.self_delivery_per_km_paise = None
    await db.commit()
    address = await _home(db, restaurant)
    await _checkout(db, restaurant, menu)

    replies = await _use(db, restaurant, address)

    assert (await _order(db)).delivery_paise == 0
    assert (await _order(db)).code in _body(replies[0])


async def test_an_ungeocoded_address_takes_the_flat_fee(
    db, restaurant, menu, monkeypatch
):
    """`unquotable`, not `no`. Nobody can price a journey to somewhere with no
    coordinates — but the order must still go through, which is the whole
    reason coverage has three states rather than two."""
    await _located(db, restaurant)
    courier = await _courier(db, restaurant, monkeypatch, fee_paise=9900)
    # Saved without geocoding, which is the normal state with no Places key.
    address = await AddressBook(db).remember(restaurant.id, DINER, HOME)
    await _checkout(db, restaurant, menu)

    await _use(db, restaurant, address)

    assert courier.quotes == []
    assert (await _order(db)).delivery_paise == 3900


async def test_a_courier_that_cannot_be_reached_does_not_stop_the_order(
    db, restaurant, menu, monkeypatch
):
    """⚠️ QUOTING FAILS SOFT, ALWAYS. A courier API having a bad afternoon must
    not stop a restaurant taking orders — `app/chat/places.py`'s rule for
    Google, applied to something a diner is waiting on."""

    class _Broken(FakeCourier):
        async def quote(self, *args, **kwargs):
            raise RuntimeError("everything is on fire")

    await _located(db, restaurant)
    restaurant.self_delivery = False  # see `_courier` — §145
    db.add(
        CourierAccount(
            restaurant_id=restaurant.id,
            provider=CourierProvider.fake,
            enabled=True,
        )
    )
    await db.commit()
    monkeypatch.setattr(registry, "build_courier", lambda account: _Broken())
    address = await _home(db, restaurant)
    await _checkout(db, restaurant, menu)

    await _use(db, restaurant, address)

    assert (await _order(db)).delivery_paise == 3900


# --------------------------------------------------------- cheaper: silent


async def test_a_cheaper_quote_is_applied_without_asking(
    db, restaurant, menu, monkeypatch
):
    """Nothing to decide, so nobody is interrupted.

    It does mean the ₹39 the cart showed was never real — but that is a pricing
    decision surfacing, not a routing one, and charging the higher of the two
    to avoid admitting it would be the actually dishonest option.
    """
    await _located(db, restaurant)
    await _courier(db, restaurant, monkeypatch, fee_paise=2500)
    address = await _home(db, restaurant)
    await _checkout(db, restaurant, menu)

    replies = await _use(db, restaurant, address)

    order = await _order(db)
    assert order.delivery_paise == 2500
    # THE §5 CHECK: the bill is still `calculate_totals`'s arithmetic, with the
    # quote as an input rather than a number this path added up itself.
    assert order.total_paise == order.subtotal_paise + order.tax_paise + 2500 + order.service_paise
    assert order.code in _body(replies[0])


async def test_an_equal_quote_is_applied_without_asking(
    db, restaurant, menu, monkeypatch
):
    """The boundary is `<=`. Asking about a fee that did not change would be
    an interruption with no question in it."""
    await _located(db, restaurant)
    await _courier(db, restaurant, monkeypatch, fee_paise=3900)
    address = await _home(db, restaurant)
    await _checkout(db, restaurant, menu)

    replies = await _use(db, restaurant, address)

    assert (await _order(db)).delivery_paise == 3900
    assert "not the" not in _body(replies[0])


# ------------------------------------------------------- dearer: one asking


async def test_a_dearer_quote_asks_before_it_places(
    db, restaurant, menu, monkeypatch
):
    """⚠️ THE RULE THIS PHASE EXISTS FOR."""
    await _located(db, restaurant)
    await _courier(db, restaurant, monkeypatch, fee_paise=9400)
    address = await _home(db, restaurant)
    await _checkout(db, restaurant, menu)

    replies = await _use(db, restaurant, address)

    # NOTHING ORDERED. The cart is intact and the diner has a decision.
    assert (await db.execute(select(Order))).scalars().all() == []
    body = _body(replies[0])
    # Names both numbers and the difference, the way `too_far_to_deliver` names
    # both distances. "Delivery is now ₹94" invites a question.
    assert "₹94" in body and "₹39" in body and "₹55" in body
    assert f"{render.ADDR}:{render.ADDR_FEE_OK}" in _ids(replies[0])
    assert f"{render.ADDR}:{render.ADDR_FEE_NO}" in _ids(replies[0])


async def test_confirming_places_at_the_fee_that_was_agreed(
    db, restaurant, menu, monkeypatch
):
    await _located(db, restaurant)
    courier = await _courier(db, restaurant, monkeypatch, fee_paise=9400)
    address = await _home(db, restaurant)
    await _checkout(db, restaurant, menu)
    await _use(db, restaurant, address)

    replies = await navigation.AddressNavigation(db).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_FEE_OK}"
    )

    order = await _order(db)
    assert order.delivery_paise == 9400
    assert order.total_paise == order.subtotal_paise + order.tax_paise + 9400 + order.service_paise
    assert order.delivery_address_text == HOME
    assert order.code in _body(replies[0])
    # ⚠️ QUOTED ONCE, NOT TWICE. Asking a courier again on the way through
    # would produce a second number and bill something other than what was just
    # agreed to.
    assert len(courier.quotes) == 1
    # And the hold is spent, so the button cannot be tapped again into a
    # second order at a price nobody re-agreed to.
    assert (await _session(db, restaurant)).pending_quote is None


async def test_declining_asks_for_somewhere_else_and_orders_nothing(
    db, restaurant, menu, monkeypatch
):
    """Not a refusal of the order — of this address's price. The same escape
    `too_far_to_deliver` offers."""
    await _located(db, restaurant)
    await _courier(db, restaurant, monkeypatch, fee_paise=9400)
    address = await _home(db, restaurant)
    await _checkout(db, restaurant, menu)
    await _use(db, restaurant, address)

    replies = await navigation.AddressNavigation(db).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_FEE_NO}"
    )

    assert (await db.execute(select(Order))).scalars().all() == []
    assert "deliver" in _body(replies[0]).lower()
    # The cart is untouched, and a typed address still reads as one.
    assert await navigation.awaiting_address(db, restaurant.id, DINER) is True
    assert (await _session(db, restaurant)).pending_quote is None


async def test_a_typed_address_is_still_understood_while_deciding(
    db, restaurant, menu, monkeypatch
):
    """"Somewhere else" must work typed as well as tapped. Clearing the address
    stage while a fee question is on screen would send their next message to
    the classifier, which has no intent for an address."""
    await _located(db, restaurant)
    await _courier(db, restaurant, monkeypatch, fee_paise=9400)
    address = await _home(db, restaurant)
    await _checkout(db, restaurant, menu)

    await _use(db, restaurant, address)

    assert await navigation.awaiting_address(db, restaurant.id, DINER) is True


# ------------------------------------------------------------- the holding


async def test_a_stale_quote_is_re_quoted_rather_than_billed(
    db, restaurant, menu, monkeypatch
):
    """⚠️ COURIERS PRICE AGAINST LIVE SUPPLY.

    A fee accepted an hour later is a different fee, and charging the old one
    because it happened to be the one we asked about is the quiet version of
    the thing this confirmation exists to prevent.
    """
    await _located(db, restaurant)
    courier = await _courier(db, restaurant, monkeypatch, fee_paise=9400)
    address = await _home(db, restaurant)
    await _checkout(db, restaurant, menu)
    await _use(db, restaurant, address)

    session = await _session(db, restaurant)
    held = dict(session.pending_quote)
    held["expires_at"] = (datetime.now(UTC) - timedelta(minutes=1)).isoformat()
    session.pending_quote = held
    await db.commit()

    replies = await navigation.AddressNavigation(db).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_FEE_OK}"
    )

    # Asked again rather than placed at the stale number — and since the answer
    # is still higher, asked again of the diner too.
    assert (await db.execute(select(Order))).scalars().all() == []
    assert len(courier.quotes) == 2
    assert f"{render.ADDR}:{render.ADDR_FEE_OK}" in _ids(replies[0])


async def test_confirming_twice_places_one_order(
    db, restaurant, menu, monkeypatch
):
    """The hold is single-use. A double-tapped confirmation is one order at one
    price, not two."""
    await _located(db, restaurant)
    await _courier(db, restaurant, monkeypatch, fee_paise=9400)
    address = await _home(db, restaurant)
    await _checkout(db, restaurant, menu)
    await _use(db, restaurant, address)

    nav = navigation.AddressNavigation(db)
    await nav.handle(restaurant, DINER, f"{render.ADDR}:{render.ADDR_FEE_OK}")
    await nav.handle(restaurant, DINER, f"{render.ADDR}:{render.ADDR_FEE_OK}")

    assert len((await db.execute(select(Order))).scalars().all()) == 1


async def test_an_unsaved_address_survives_the_confirmation(
    db, restaurant, menu, monkeypatch
):
    """⚠️ THE CASE AN ID ALONE WOULD LOSE.

    A diner who unticked "save this address" has an object with no row behind it
    (`id is None`), so the held quote carries the fields rather than a pointer.
    Without that, confirming a fee would place the order with nowhere to go.
    """
    await _located(db, restaurant)
    await _courier(db, restaurant, monkeypatch, fee_paise=9400)
    await _checkout(db, restaurant, menu)

    once = await AddressBook(db).remember(
        restaurant.id, DINER, OFFICE, landmark="Cyber Towers", persist=False
    )
    once.latitude = DOOR_LAT
    once.longitude = DOOR_LNG
    assert once.id is None

    await navigation.CartNavigation(db).place(restaurant, DINER, once)
    await navigation.AddressNavigation(db).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_FEE_OK}"
    )

    order = await _order(db)
    assert OFFICE in order.delivery_address_text
    assert order.delivery_paise == 9400
    # Still not saved — confirming a fee is not consent to keep an address.
    assert await AddressBook(db).saved(restaurant.id, DINER) == []


# ----------------------------------------------------------------- tenancy


async def test_a_held_quote_cannot_reach_another_diners_address(
    db, restaurant, menu, monkeypatch
):
    """THE ONE THAT MATTERS. The button carries no id, so the only thing trusted
    is what we wrote a message ago — and a saved id is still re-read through
    `AddressBook.get`, which scopes by restaurant AND diner."""
    await _located(db, restaurant)
    await _courier(db, restaurant, monkeypatch, fee_paise=9400)
    theirs = await _home(db, restaurant, diner=STRANGER, raw=OFFICE)
    mine = await _home(db, restaurant)
    await _checkout(db, restaurant, menu)
    await _use(db, restaurant, mine)

    session = await _session(db, restaurant)
    forged = dict(session.pending_quote)
    forged["address_id"] = theirs.id
    session.pending_quote = forged
    await db.commit()

    await navigation.AddressNavigation(db).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_FEE_OK}"
    )

    # Nothing placed, and emphatically nothing placed to somebody else's home.
    assert (await db.execute(select(Order))).scalars().all() == []


async def test_a_quote_is_never_asked_for_an_empty_cart(
    db, restaurant, menu, monkeypatch
):
    """A billable courier call to price an order that is about to be refused is
    exactly the kind of waste nobody would ever see in a log."""
    await _located(db, restaurant)
    courier = await _courier(db, restaurant, monkeypatch, fee_paise=9400)
    address = await _home(db, restaurant)

    await navigation.CartNavigation(db).place(restaurant, DINER, address)

    assert courier.quotes == []
    assert (await db.execute(select(Order))).scalars().all() == []


# ------------------------------------------------- the override, directly


async def test_the_override_replaces_the_flat_fee_and_nothing_else(
    db, restaurant, menu
):
    """One input changes; the rest of the bill is computed as it always was."""
    # An override is a COURIER's quote, and `calculate_totals` ignores one on a
    # self-delivering restaurant on purpose (§145 made that every restaurant by
    # default). Routed to couriers here so the override is the thing under test.
    restaurant.self_delivery = False
    await db.commit()
    await _fill_cart(db, restaurant, menu)
    service = CartService(db)
    cart = await service.get_cart(restaurant.id, DINER)

    flat = await service.calculate_totals(cart, restaurant.id)
    quoted = await service.calculate_totals(
        cart, restaurant.id, delivery_paise_override=9400
    )

    assert flat.delivery_paise == 3900
    assert quoted.delivery_paise == 9400
    assert quoted.subtotal_paise == flat.subtotal_paise
    assert quoted.tax_paise == flat.tax_paise
    assert quoted.total_paise == flat.total_paise + (9400 - 3900)


async def test_an_empty_cart_is_never_charged_delivery_quote_or_not(
    db, restaurant, menu
):
    """There is nothing to carry. An override must not resurrect a fee the flat
    path would not have charged either."""
    service = CartService(db)
    cart = await service.get_cart(restaurant.id, DINER, create=True)

    totals = await service.calculate_totals(
        cart, restaurant.id, delivery_paise_override=9400
    )

    assert totals.delivery_paise == 0
    assert totals.total_paise == 0


async def test_a_negative_override_is_floored_at_zero(db, restaurant, menu):
    """A courier cannot pay a diner to accept dinner. Clamped rather than
    trusted, because this number crosses a network boundary before it gets
    here."""
    # An override is a COURIER's quote, and `calculate_totals` ignores one on a
    # self-delivering restaurant on purpose (§145 made that every restaurant by
    # default). Routed to couriers here so the override is the thing under test.
    restaurant.self_delivery = False
    await db.commit()
    await _fill_cart(db, restaurant, menu)
    service = CartService(db)
    cart = await service.get_cart(restaurant.id, DINER)

    totals = await service.calculate_totals(
        cart, restaurant.id, delivery_paise_override=-500
    )

    assert totals.delivery_paise == 0


# ============ the last thing read before money moves ============


async def test_the_dearer_quote_names_what_they_will_actually_pay(
    db, restaurant, menu, monkeypatch
):
    """⚠️ THE BUTTON UNDER THIS MESSAGE SAYS "Place order".

    It named a delivery delta — "₹94, not the ₹39 shown, ₹55 more" — and never
    the payable total. The recomputed total appeared only AFTER the order
    existed, in the confirmation. A final confirmation that does not state the
    amount being confirmed is not one.
    """
    await _located(db, restaurant)
    await _courier(db, restaurant, monkeypatch, fee_paise=9900)
    address = await _home(db, restaurant)
    await _checkout(db, restaurant, menu)

    replies = await _use(db, restaurant, address)

    body = str(replies)
    assert "not the" in body, "it still names both delivery figures"
    assert "in total" in body, "and now the payable total"
    assert not (await db.execute(select(Order))).scalars().all(), "nothing ordered"


async def test_the_named_total_is_the_one_that_gets_charged(
    db, restaurant, menu, monkeypatch
):
    """⚠️ A NUMBER SHOWN AND A NUMBER BILLED THAT DIFFER IS WORSE THAN NO
    NUMBER. The confirmation recomputes through `calculate_totals`, the only
    place these numbers are produced — so it must equal what the order lands
    on when they tap through."""
    import re

    await _located(db, restaurant)
    await _courier(db, restaurant, monkeypatch, fee_paise=9900)
    address = await _home(db, restaurant)
    await _checkout(db, restaurant, menu)

    replies = await _use(db, restaurant, address)
    shown = re.search(r"That makes it ₹([\d,]+(?:\.\d+)?) in total", str(replies))
    assert shown, f"no total in {replies}"

    await navigation.AddressNavigation(db).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_FEE_OK}"
    )
    order = await _order(db)

    # Compared in paise, not in formatted rupees — "442.50" and "442.5" are the
    # same money and a string test would fail on the zero.
    shown_paise = round(float(shown.group(1).replace(",", "")) * 100)
    assert shown_paise == order.total_paise, (
        f"showed {shown_paise} paise but charged {order.total_paise}"
    )
