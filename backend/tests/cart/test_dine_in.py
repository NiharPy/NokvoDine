"""Dine-in: one cart for a table, and a fee charged once a sitting.

⚠️ **THE TWO TESTS THAT MATTER MOST ARE
`test_two_diners_ordering_the_same_dish_are_two_lines` AND
`test_a_second_round_is_charged_no_fee`.**

The first is the one widening `uq_cart_line` was for, and the constraint alone
does not deliver it: `add_item`'s lookup is what finds a line to increment, and
without the diner in its WHERE it merges Bob's biryani into Alice's — one line,
one charge, one plate for a table expecting two, and nothing raised anywhere.

The second is the fee. ₹5 is per SITTING, not per round, so a table ordering
starters then mains then dessert owes ₹5 and not ₹15. `calculate_totals` DERIVES
that from the sitting's own orders rather than reading a marker — a marker would
have needed clearing by every path that undoes a round, and a test that only
ever placed one round would pass against a fee charged every time.
"""

from __future__ import annotations

from decimal import Decimal

import pytest

from app.cart.service import DINE_IN_PLATFORM_FEE_PAISE, CartService
from app.dine_in import sittings
from app.models.cart import CartStatus
from app.models.order import CancelledBy, FulfilmentMode, OrderStatus
from app.models.table import RestaurantTable, TableSitting
from app.orders import payments
from app.orders.service import OrderService

from tests.cart.conftest import DINER

ALICE = DINER
BOB = "919000000088"


def _body(payload: dict) -> str:
    """The text of a reply, whichever shape WhatsApp wants it in."""
    if "text" in payload:
        return payload["text"]["body"]
    return payload["interactive"]["body"]["text"]


@pytest.fixture
def carts(db):
    return CartService(db)


@pytest.fixture
def orders(db):
    return OrderService(db)


@pytest.fixture
async def table(db, restaurant):
    """One table, with dine-in switched on for the restaurant."""
    restaurant.dine_in_enabled = True
    row = RestaurantTable(restaurant_id=restaurant.id, code="TBLK7M2P", label="7")
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


@pytest.fixture
async def seated(db, table):
    """Alice and Bob, both at table 7."""
    sitting = await sittings.open_at(db, table, ALICE, display_name="Alice Smith")
    await sittings.open_at(db, table, BOB, display_name="Bob")
    return sitting


# ------------------------------------------------------------ the shared cart


async def test_both_diners_reach_one_cart(carts, db, restaurant, menu, seated):
    """The whole feature, in one assertion: two phones, one cart."""
    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    await carts.add_item(restaurant.id, BOB, menu["butter_naan"].id, 2)

    for diner in (ALICE, BOB):
        cart = await carts.get_cart(restaurant.id, diner)
        assert cart is not None
        assert cart.table_sitting_id == seated.id
        assert {line.menu_item_id for line in cart.items} == {
            menu["chicken_biryani"].id,
            menu["butter_naan"].id,
        }


async def test_the_shared_cart_belongs_to_the_table_not_a_person(
    carts, db, restaurant, menu, seated
):
    """⚠️ `diner_wa_id` IS THE `''` SENTINEL, NOT ALICE. Keying the table's cart
    to whoever scanned first would make `uq_active_cart_per_diner` block that
    person from ever opening a second sitting, and would hand them the table's
    bill if they later ordered delivery."""
    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)

    cart = await carts.get_cart(restaurant.id, ALICE)
    assert cart.diner_wa_id == ""
    assert cart.fulfilment_mode is FulfilmentMode.dine_in
    # The table answered the question, so the greeting must not ask it again.
    assert cart.fulfilment_chosen is True


async def test_two_diners_ordering_the_same_dish_are_two_lines(
    carts, db, restaurant, menu, seated
):
    """⚠️ **THE MERGE THAT WOULD HAVE SENT ONE PLATE TO A TABLE OF TWO.**

    Widening `uq_cart_line` is not what delivers this — `add_item`'s own lookup
    is. Without `added_by_wa_id` in its WHERE it finds Alice's line, increments
    it to ×2 and attributes both to her: the bill is right by luck, the ticket
    says one person ordered two, and nobody can tell whose is whose.
    """
    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    await carts.add_item(restaurant.id, BOB, menu["chicken_biryani"].id, 1)

    cart = await carts.get_cart(restaurant.id, ALICE)
    assert len(cart.items) == 2
    assert {line.added_by_wa_id for line in cart.items} == {ALICE, BOB}
    assert all(line.quantity == 1 for line in cart.items)


async def test_one_diner_adding_twice_still_merges(
    carts, db, restaurant, menu, seated
):
    """The other half of the same rule: the diner is part of the key, so the
    SAME diner adding again is still one line at ×2. A fix that split every
    repeat add into its own line would pass the test above and break this."""
    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)

    cart = await carts.get_cart(restaurant.id, ALICE)
    assert len(cart.items) == 1
    assert cart.items[0].quantity == 2


async def test_a_personal_cart_is_untouched_by_sitting_down(
    carts, db, restaurant, menu, table
):
    """⚠️ SOMEBODY WHO LEFT A DELIVERY ORDER HALF-BUILT THIS MORNING MUST NOT
    FIND IT ON THE TABLE'S BILL. The personal cart is still there, still a
    delivery, waiting for them afterwards."""
    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    personal = await carts.get_cart(restaurant.id, ALICE)
    assert personal.table_sitting_id is None

    await sittings.open_at(db, table, ALICE)
    await carts.add_item(restaurant.id, ALICE, menu["butter_naan"].id, 1)

    table_cart = await carts.get_cart(restaurant.id, ALICE)
    assert table_cart.id != personal.id
    assert [line.menu_item_id for line in table_cart.items] == [
        menu["butter_naan"].id
    ]
    # And the delivery cart still holds exactly what it held.
    await db.refresh(personal)
    assert personal.status is CartStatus.active
    assert [line.menu_item_id for line in personal.items] == [
        menu["chicken_biryani"].id
    ]


async def test_a_diner_who_is_not_seated_is_unaffected(
    carts, db, restaurant, menu, table
):
    """The regression guard for every order on the platform: no sitting, no
    change. `seated_at` returns None and everything behaves as it did."""
    await carts.add_item(restaurant.id, BOB, menu["chicken_biryani"].id, 1)

    cart = await carts.get_cart(restaurant.id, BOB)
    assert cart.table_sitting_id is None
    assert cart.diner_wa_id == BOB
    assert cart.fulfilment_mode is FulfilmentMode.delivery
    assert cart.items[0].added_by_wa_id == "", "the sentinel, not the diner"


# ------------------------------------------- changing what is in a shared cart


async def test_anyone_at_the_table_can_change_any_line(
    carts, db, restaurant, menu, seated
):
    """⚠️ **THE BUG §190 SHIPPED, AND THE TEST THAT WAS MISSING.**

    `_owned_cart_item` compared the cart's `diner_wa_id` to the caller's. A
    table's cart carries the `''` sentinel, so that comparison was `'' != '919…'`
    for everybody — and every removal and every quantity change raised
    `CartItemNotFound`, including for the diner who added the line. §190's own
    tests only ever ADDED to a shared cart and placed it, so nothing went
    through here at all and the symptom was a silent refusal.

    Ownership on a shared cart is a SEAT, and any diner at the sitting may
    change any line — people sharing one bill at one table are not strangers,
    and a quantity dropdown that only worked on your own dishes would ignore
    half of what somebody set.
    """
    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    cart = await carts.get_cart(restaurant.id, ALICE)
    alices_line = cart.items[0].id

    # Bob, at the same table, raises the quantity on Alice's dish.
    await carts.update_item_quantity(restaurant.id, BOB, alices_line, 3)
    assert (await carts.get_cart(restaurant.id, BOB)).items[0].quantity == 3

    # And removes it.
    await carts.remove_item(restaurant.id, BOB, alices_line)
    assert (await carts.get_cart(restaurant.id, ALICE)) is None or not (
        await carts.get_cart(restaurant.id, ALICE)
    ).items


async def test_a_diner_who_is_not_at_the_table_cannot_touch_its_cart(
    carts, db, restaurant, menu, seated
):
    """⚠️ **AND THE PERMISSION IS A SEAT, NOT A FREE-FOR-ALL.** Somebody who
    scanned nothing — or whose own table was closed — must not reach a stranger's
    bill. This is the half of the fix that stops "anyone at the table" becoming
    "anyone at all"."""
    from app.cart.errors import CartItemNotFound

    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    line = (await carts.get_cart(restaurant.id, ALICE)).items[0].id
    stranger = "919000000099"

    with pytest.raises(CartItemNotFound):
        await carts.update_item_quantity(restaurant.id, stranger, line, 5)
    with pytest.raises(CartItemNotFound):
        await carts.remove_item(restaurant.id, stranger, line)


async def test_a_personal_cart_is_still_only_its_own_diners(
    carts, db, restaurant, menu
):
    """The regression guard for every delivery order: ownership of a personal
    cart is unchanged, and one diner still cannot reach another's."""
    from app.cart.errors import CartItemNotFound

    await carts.add_item(restaurant.id, BOB, menu["chicken_biryani"].id, 1)
    line = (await carts.get_cart(restaurant.id, BOB)).items[0].id

    with pytest.raises(CartItemNotFound):
        await carts.remove_item(restaurant.id, ALICE, line)
    # And its own diner still can.
    await carts.update_item_quantity(restaurant.id, BOB, line, 2)
    assert (await carts.get_cart(restaurant.id, BOB)).items[0].quantity == 2


# ---------------------------------------------------- "it" at a shared table


async def test_remove_it_means_the_askers_own_line(carts, db, restaurant, menu, seated):
    """⚠️ **THE BUG THIS WOULD HAVE SHIPPED: ONE DINER SILENTLY DELETING
    ANOTHER'S FOOD.**

    `ReferentResolver`'s second branch is "exactly one line in the cart: 'it'
    cannot mean anything else" — true of one person's cart, false of a table's.
    Before the fix, Bob saying "remove it" while the cart held Alice's single
    dish resolved to HER line, with `Outcome.resolved` and no ambiguity flagged.
    Nothing would have errored and nothing would have told Alice.
    """
    from app.cart.commands import CartOperation, CartProposal
    from app.cart.resolver import Outcome, ReferentResolver

    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    await carts.add_item(restaurant.id, BOB, menu["butter_naan"].id, 1)
    cart = await carts.get_cart(restaurant.id, BOB)

    resolved = await ReferentResolver(db).resolve(
        CartProposal(operation=CartOperation.remove, item_reference="it"),
        restaurant.id, BOB, cart
    )

    assert resolved.outcome is Outcome.resolved
    assert resolved.item_name == "Butter Naan", "Bob's own line, not Alice's"
    mine = [line for line in cart.items if line.added_by_wa_id == BOB]
    assert resolved.cart_item_id == mine[0].id


async def test_a_diner_with_no_lines_can_still_act_for_the_table(
    carts, db, restaurant, menu, seated
):
    """The other half of the same decision, so it stays a decision: a shared
    bill means anyone at the table may fix anyone's order. A diner who has
    added nothing falls through to the table's lines rather than being told
    their cart is empty."""
    from app.cart.commands import CartOperation, CartProposal
    from app.cart.resolver import Outcome, ReferentResolver

    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    cart = await carts.get_cart(restaurant.id, BOB)

    resolved = await ReferentResolver(db).resolve(
        CartProposal(operation=CartOperation.remove, item_reference="it"),
        restaurant.id, BOB, cart
    )

    assert resolved.outcome is Outcome.resolved
    assert resolved.item_name == "Chicken Biryani"


async def test_the_ambiguous_question_does_not_offer_one_dish_twice(
    carts, db, restaurant, menu, seated
):
    """Two diners ordering the same dish used to make the candidate list read
    "Chicken Biryani or Chicken Biryani?" — a question with no answer. Narrowing
    to the asker's own lines fixes it without the list learning about diners."""
    from app.cart.commands import CartOperation, CartProposal
    from app.cart.resolver import Outcome, ReferentResolver

    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    await carts.add_item(restaurant.id, BOB, menu["chicken_biryani"].id, 1)
    await carts.add_item(restaurant.id, BOB, menu["butter_naan"].id, 1)
    cart = await carts.get_cart(restaurant.id, BOB)

    resolved = await ReferentResolver(db).resolve(
        CartProposal(operation=CartOperation.remove, item_reference="it"),
        restaurant.id, BOB, cart
    )

    assert resolved.outcome is Outcome.ambiguous
    assert sorted(resolved.candidates) == ["Butter Naan", "Chicken Biryani"]
    assert len(resolved.candidates) == len(set(resolved.candidates))


async def test_the_cart_names_who_ordered_what(carts, db, restaurant, menu, seated):
    """⚠️ **FOUR LINES WITH NOBODY'S NAME AGAINST THEM IS A LIST NOBODY CAN
    CHECK.** The diner who ordered the paneer cannot tell whether it is in
    there, and the one paying cannot tell what they are paying for."""
    from app.chat.navigation import CartNavigation

    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    await carts.add_item(restaurant.id, BOB, menu["butter_naan"].id, 2)

    replies = await CartNavigation(db).summary(restaurant.id, ALICE)
    body = _body(replies[0])

    assert "Chicken Biryani · Alice" in body
    assert "Butter Naan · Bob" in body
    # And it says where the food is going, which is neither a delivery nor a
    # collection.
    assert "bring it to your table" in body
    # ⚠️ AND IT DOES NOT OFFER TO DELIVER THEIR DINNER SOMEWHERE ELSE. The mode
    # switch exists to undo a tap; dine-in was established by the sticker on
    # the table they are sitting at, and the way out is staff closing it.
    assert "instead" not in str(replies[0])


async def test_a_personal_cart_names_nobody(carts, db, restaurant, menu):
    """The common case must stay byte for byte what it was: every delivery and
    collection cart in the product renders through the same function."""
    from app.chat.navigation import CartNavigation

    await carts.add_item(restaurant.id, BOB, menu["chicken_biryani"].id, 1)

    replies = await CartNavigation(db).summary(restaurant.id, BOB)
    body = _body(replies[0])

    assert "Chicken Biryani" in body
    assert " · " not in body


async def test_the_flow_cart_screen_names_them_too(
    carts, db, restaurant, menu, seated
):
    """⚠️ **FOUR SURFACES RENDER CART LINES, AND A DINER MUST NOT SEE NAMES ON
    SOME AND NOT OTHERS.** The chat summary had them first; the checkout Flow's
    own cart screen is where somebody actually taps Place order, and a form
    listing four unattributed dishes is the one screen a table cannot check.

    The label is a data slot, so this needed no republish — which is the only
    reason it was possible at all. See §190.
    """
    from app.chat import flow as flowmod
    from app.chat.navigation import CartNavigation
    from app.dine_in import sittings as s

    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    await carts.add_item(restaurant.id, BOB, menu["butter_naan"].id, 1)
    lines, totals = await CartNavigation(db)._view(restaurant.id, ALICE)

    built = flowmod.screen_data(
        lines,
        totals,
        [],
        orderers=await s.labels_at(db, restaurant.id, ALICE),
    )

    labels = [built["data"][f"l{n}_label"] for n in (1, 2)]
    assert any("Chicken Biryani · Alice" in label for label in labels), labels
    assert any("Butter Naan · Bob" in label for label in labels), labels
    # ⚠️ THE NAME BEFORE THE PRICE: these labels truncate on a narrow handset,
    # and losing the tail must not lose whose dish it is.
    assert labels[0].index("·") < labels[0].index("—")


async def test_the_flow_cart_screen_names_nobody_on_a_delivery(
    carts, db, restaurant, menu
):
    """`labels_at` returns None off a table, so the common path does not even
    run the lookup — and the label is byte for byte what it always was."""
    from app.chat import flow as flowmod
    from app.chat.navigation import CartNavigation
    from app.dine_in import sittings as s

    await carts.add_item(restaurant.id, BOB, menu["chicken_biryani"].id, 1)
    lines, totals = await CartNavigation(db)._view(restaurant.id, BOB)

    assert await s.labels_at(db, restaurant.id, BOB) is None
    built = flowmod.screen_data(lines, totals, [], orderers=None)

    assert " · " not in built["data"]["l1_label"]


# ------------------------------------------------------------------- the fee


async def test_a_sitting_is_charged_five_rupees_once(
    carts, db, restaurant, menu, seated
):
    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    cart = await carts.get_cart(restaurant.id, ALICE)

    totals = await carts.calculate_totals(cart, restaurant.id)

    assert totals.mode is FulfilmentMode.dine_in
    assert totals.platform_fee_paise == DINE_IN_PLATFORM_FEE_PAISE == 500
    # ⚠️ AND THE DINER IS CHARGED NOTHING, whatever the kitchen's switch says.
    assert totals.service_paise == 0
    assert totals.fee_borne_by_restaurant is True
    # No delivery line, and no "₹10/km once you tell me where" either.
    assert totals.delivery_paise == 0
    assert totals.delivery_per_km_paise is None
    assert totals.unpriced_delivery is False


async def test_the_diner_is_never_charged_even_when_the_kitchen_passes_it_on(
    carts, db, restaurant, menu, seated
):
    """§185 let a restaurant choose who pays. On dine-in there is no choice —
    a commercial term, not a bug — and this is where that is visible."""
    restaurant.fee_borne_by_restaurant = False
    await db.commit()
    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)

    totals = await carts.calculate_totals(
        await carts.get_cart(restaurant.id, ALICE), restaurant.id
    )

    assert totals.service_paise == 0
    assert totals.platform_fee_paise == 500


async def test_a_round_under_fifty_rupees_carries_no_fee(
    carts, db, restaurant, menu, seated
):
    """⚠️ **A TABLE WHOSE FIRST ACT IS A ₹40 COKE HAS NOT HAD A MEAL.** ₹5 on it
    is an eighth of the bill — and because the fee is once per sitting either
    way, taking it there means NOT taking it on the ₹900 of food that follows.

    Takeaway is deliberately different: one order, charged from the first rupee
    (§187). The threshold is a dine-in term because a sitting is a visit.
    """
    await carts.add_item(restaurant.id, ALICE, menu["coke"].id, 1)

    totals = await carts.calculate_totals(
        await carts.get_cart(restaurant.id, ALICE), restaurant.id
    )

    assert totals.subtotal_paise == 4000
    assert totals.platform_fee_paise == 0
    assert totals.service_paise == 0


async def test_fifty_exactly_is_under_the_line(carts, db, restaurant, menu, seated):
    """"Above ₹50" is above, not at. Pinned because a `>=` here would be
    invisible — nobody orders exactly ₹50 often enough to notice."""
    await carts.add_item(restaurant.id, ALICE, menu["coke"].id, 1)
    cart = await carts.get_cart(restaurant.id, ALICE)
    cart.items[0].unit_price_paise = 5000
    await db.commit()

    totals = await carts.calculate_totals(
        await carts.get_cart(restaurant.id, ALICE), restaurant.id
    )

    assert totals.subtotal_paise == 5000
    assert totals.platform_fee_paise == 0, "₹50 is not above ₹50"


async def test_the_threshold_is_the_subtotal_and_not_the_total(
    carts, db, restaurant, menu, seated
):
    """⚠️ **"ABOVE ₹50" IS A SENTENCE ABOUT FOOD, AND THIS IS THE CASE THAT CAN
    ONLY PASS IF IT IS READ THAT WAY.** ₹48 of food at 18% is ₹56.64 all in —
    over the line on the total, under it on the subtotal. Comparing the total
    would make the threshold depend on the kitchen's own tax rate, so the same
    plate would be charged at one restaurant and not at another.
    """
    restaurant.tax_rate = Decimal("0.18")
    await db.commit()
    await carts.add_item(restaurant.id, ALICE, menu["coke"].id, 1)
    cart = await carts.get_cart(restaurant.id, ALICE)
    cart.items[0].unit_price_paise = 4800
    await db.commit()

    totals = await carts.calculate_totals(
        await carts.get_cart(restaurant.id, ALICE), restaurant.id
    )

    assert totals.subtotal_paise == 4800
    assert totals.total_paise > 5000, "over the line on the total"
    assert totals.platform_fee_paise == 0, "under it on the food, which is what counts"


async def test_a_small_first_round_leaves_the_fee_for_the_next_one(
    orders, carts, db, restaurant, menu, seated
):
    """⚠️ **A THRESHOLD, NOT A WAIVER FOR THE WHOLE SITTING.** A table that
    starts with drinks and then orders food still owes NOKVO its ₹5 — the fee is
    charged on the first round that clears ₹50, which falls out of asking
    whether any order has CARRIED a fee rather than whether one was placed."""
    await carts.add_item(restaurant.id, ALICE, menu["coke"].id, 1)
    small = await orders.place_order(restaurant.id, ALICE)
    assert small.subtotal_paise == 4000
    assert small.service_paise == 0, "under the threshold"

    await carts.add_item(restaurant.id, BOB, menu["chicken_biryani"].id, 1)
    proper = await orders.place_order(restaurant.id, BOB)

    assert proper.subtotal_paise > 5000
    assert proper.service_paise == 500, "the first round that cleared ₹50"

    # And a third round is free again, because the sitting has now paid.
    await carts.add_item(restaurant.id, ALICE, menu["gulab_jamun"].id, 2)
    dessert = await orders.place_order(restaurant.id, ALICE)
    assert dessert.subtotal_paise > 5000
    assert dessert.service_paise == 0


async def test_a_collection_is_charged_from_the_first_rupee(
    carts, db, restaurant, menu
):
    """The other side of the threshold, so it stays a dine-in term rather than
    drifting into a platform-wide rule. §187 priced a collection per order."""
    await carts.add_item(restaurant.id, BOB, menu["coke"].id, 1)
    cart = await carts.get_cart(restaurant.id, BOB)
    cart.fulfilment_mode = FulfilmentMode.takeaway
    await db.commit()

    totals = await carts.calculate_totals(
        await carts.get_cart(restaurant.id, BOB), restaurant.id
    )

    assert totals.subtotal_paise == 4000
    assert totals.platform_fee_paise == 500, "a collection has no threshold"


async def test_a_second_round_is_charged_no_fee(
    orders, carts, db, restaurant, menu, seated
):
    """⚠️ **ONCE PER SITTING, NOT PER ROUND.** Starters, then mains, then
    dessert is three orders and ₹5 — not ₹15. A test that placed one round
    would pass against a fee charged every time."""
    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    first = await orders.place_order(restaurant.id, ALICE)

    assert first.service_paise == 500

    # Round two, from the other phone at the same table.
    await carts.add_item(restaurant.id, BOB, menu["butter_naan"].id, 2)
    second = await orders.place_order(restaurant.id, BOB)

    assert second.table_sitting_id == seated.id
    assert second.service_paise == 0, "the sitting already paid NOKVO"
    # The kitchen keeps the whole of round two.
    assert payments.restaurant_share_paise(second) == second.total_paise


async def test_the_fee_comes_back_when_its_round_is_cancelled(
    orders, carts, db, restaurant, menu, seated
):
    """⚠️ **A TABLE WHOSE FIRST ROUND DIED MUST NOT EAT FOR FREE.** The fee was
    charged against an order that did not happen.

    ⚠️ **AND NOTHING CLEARS A MARKER TO MAKE THIS WORK**, which is the point:
    the fee is derived from the sitting's own orders, so a cancellation stops
    counting the instant it happens. A stamped column would have needed every
    cancelling path to remember, and this test would have passed against two of
    the three remembering."""
    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    first = await orders.place_order(restaurant.id, ALICE)
    assert first.service_paise == 500

    await orders.set_status(
        restaurant.id, first.code, OrderStatus.cancelled, by=CancelledBy.restaurant
    )

    await carts.add_item(restaurant.id, BOB, menu["butter_naan"].id, 1)
    second = await orders.place_order(restaurant.id, BOB)
    assert second.service_paise == 500


async def test_a_sitting_has_no_order_minimum(carts, db, restaurant, menu, seated):
    """⚠️ **A TABLE MID-MEAL MUST NOT BE REFUSED A DESSERT ROUND.**

    `min_order_paise` asks whether an order is worth fulfilling, and the answer
    is about dispatch: a ₹120 delivery costs more in rider than it earns.
    Dine-in has no dispatch — the kitchen is already serving this table — and
    rounds are small by nature. This was found by a test, not by design: the
    second round of a ₹440 meal was refused as "below the minimum".

    The minimum is reported as 0 rather than branched around at placement, so
    every screen that would print "₹200 minimum" stays silent without being
    taught about modes.
    """
    restaurant.min_order_paise = 20000
    await db.commit()
    await carts.add_item(restaurant.id, ALICE, menu["butter_naan"].id, 1)

    totals = await carts.calculate_totals(
        await carts.get_cart(restaurant.id, ALICE), restaurant.id
    )

    assert totals.subtotal_paise < 20000
    assert totals.minimum_paise == 0
    assert totals.meets_minimum is True


async def test_a_collection_keeps_its_minimum(carts, db, restaurant, menu):
    """The other side of that decision, so it stays a decision. §169 priced a
    collection as an order the kitchen cooks for somebody who is not there, and
    that minimum is unchanged."""
    restaurant.min_order_paise = 20000
    await db.commit()
    await carts.add_item(restaurant.id, BOB, menu["butter_naan"].id, 1)
    cart = await carts.get_cart(restaurant.id, BOB)
    cart.fulfilment_mode = FulfilmentMode.takeaway
    await db.commit()

    totals = await carts.calculate_totals(
        await carts.get_cart(restaurant.id, BOB), restaurant.id
    )

    assert totals.minimum_paise == 20000
    assert totals.meets_minimum is False


# ----------------------------------------------------------------- the round


async def test_a_round_carries_the_table_and_who_ordered_what(
    orders, carts, db, restaurant, menu, seated
):
    """The kitchen ticket's whole job: which table, and whose plate is whose."""
    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    await carts.add_item(restaurant.id, BOB, menu["butter_naan"].id, 2)

    order = await orders.place_order(restaurant.id, BOB)

    assert order.fulfilment_mode is FulfilmentMode.dine_in
    assert order.table_sitting_id == seated.id
    # Whoever tapped Pay owns the bill; the lines keep their own authors.
    assert order.diner_wa_id == BOB
    attributed = {line.name: line.ordered_by_name for line in order.items}
    assert attributed == {"Chicken Biryani": "Alice", "Butter Naan": "Bob"}
    assert {line.ordered_by_wa_id for line in order.items} == {ALICE, BOB}


async def test_the_next_round_starts_an_empty_cart_on_the_same_sitting(
    orders, carts, db, restaurant, menu, seated
):
    """`mark_ordered` closes the round and the partial index frees the slot, so
    the next add mints a fresh cart on the same sitting with no new code."""
    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    await orders.place_order(restaurant.id, ALICE)

    assert await carts.get_cart(restaurant.id, ALICE) is None

    await carts.add_item(restaurant.id, BOB, menu["butter_naan"].id, 1)
    second = await carts.get_cart(restaurant.id, BOB)
    assert second.table_sitting_id == seated.id
    assert len(second.items) == 1


# --------------------------------------------------------------- the sitting


async def test_a_second_scan_joins_rather_than_opening_a_second_sitting(
    db, table
):
    first = await sittings.open_at(db, table, ALICE)
    second = await sittings.open_at(db, table, BOB)

    assert first.id == second.id
    assert await sittings.labels(db, first.id) == {
        ALICE: f"…{ALICE[-4:]}",
        BOB: f"…{BOB[-4:]}",
    }


async def test_scanning_the_same_sticker_twice_is_one_person(db, table):
    sitting = await sittings.open_at(db, table, ALICE)
    await sittings.open_at(db, table, ALICE, display_name="Alice")

    labels = await sittings.labels(db, sitting.id)
    assert labels == {ALICE: "Alice"}, "a name learned on the second scan sticks"


async def test_moving_tables_leaves_the_first_one(db, restaurant, table):
    """⚠️ A DINER IS IN AT MOST ONE OPEN SITTING, AND IT IS AN INVARIANT IN THE
    DATA. Otherwise "which cart is this diner's" has one answer per reader."""
    other = RestaurantTable(restaurant_id=restaurant.id, code="TBLJ3N8Q", label="9")
    db.add(other)
    await db.commit()
    await db.refresh(other)

    first = await sittings.open_at(db, table, ALICE)
    moved = await sittings.open_at(db, other, ALICE)

    assert first.id != moved.id
    assert await sittings.labels(db, first.id) == {}
    assert ALICE in await sittings.labels(db, moved.id)


async def test_a_dine_in_round_goes_to_the_kitchen_unpaid(
    orders, carts, db, restaurant, menu, seated, monkeypatch
):
    """⚠️ **§205: THE MODE DECIDES THIS, NOT THE DEPLOYMENT SWITCH.**

    With diner payments ON, a delivery is born `pending_payment` and the kitchen
    cannot see it until Cashfree says otherwise. A dine-in round must not be:
    the table orders starters, then mains, then dessert, and a waiter asking for
    a card between courses is not the product — worse, `pending_payment` is
    invisible to the kitchen, so the food would never be cooked at all.
    """
    from app.orders import payments as pay

    from app.core.config import settings as _settings

    monkeypatch.setattr(pay, "enabled", lambda restaurant: True)
    # §230: the tab is a per-restaurant column now, and it defaults ON — this
    # line was `monkeypatch.setattr(settings, "dine_in_running_tab", True)`
    # and is kept as an explicit premise rather than inherited from a default.
    restaurant.dine_in_running_tab = True


    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    served = await orders.place_order(restaurant.id, ALICE)

    assert served.status is OrderStatus.new, "the kitchen has to be able to see it"
    assert served.paid_at is None, "and nobody has paid for it yet"


async def test_closing_a_table_that_still_owes_is_refused(
    orders, carts, db, restaurant, menu, seated, monkeypatch
):
    """⚠️ **THE CHANGE §205 COULD NOT SHIP WITHOUT.**

    `close()` used to cancel every unpaid round, and that was right while money
    arrived BEFORE the kitchen saw one — nothing had been cooked. A running tab
    inverts it: an unpaid round is food that was cooked, carried out and eaten.
    Cancelling it would restore portions somebody has already finished and tell
    them they "haven't been charged" for the meal they just had.

    The sweeper runs this on a three-hour timer, which a long meal reaches by
    design — so without the refusal, §205 would write off real dinners.
    """
    from app.orders import payments as pay

    from app.core.config import settings as _settings

    monkeypatch.setattr(pay, "enabled", lambda restaurant: True)
    # §230: the tab is a per-restaurant column now, and it defaults ON — this
    # line was `monkeypatch.setattr(settings, "dine_in_running_tab", True)`
    # and is kept as an explicit premise rather than inherited from a default.
    restaurant.dine_in_running_tab = True

    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 2)
    served = await orders.place_order(restaurant.id, ALICE)

    with pytest.raises(sittings.Unsettled) as refused:
        await sittings.close(db, seated, restaurant)

    assert refused.value.rounds == 1
    assert refused.value.owed_paise == served.total_paise
    # ⚠️ AND IT LEFT EVERYTHING ALONE. A refusal that had already abandoned the
    # cart or cancelled half the rounds would be worse than closing.
    await db.refresh(served)
    await db.refresh(seated)
    assert served.status is OrderStatus.new
    assert seated.closed_at is None


async def test_the_tab_is_the_sum_of_the_rounds(
    orders, carts, db, restaurant, menu, seated, monkeypatch
):
    """⚠️ DERIVED, NEVER STORED — §190's rule for the ₹5 fee, applied to the
    whole bill. A running total on the sitting is a second writer, and the day
    one path forgets it the table is billed for food it did not eat."""
    from app.orders import payments as pay

    from app.core.config import settings as _settings

    monkeypatch.setattr(pay, "enabled", lambda restaurant: True)
    # §230: the tab is a per-restaurant column now, and it defaults ON — this
    # line was `monkeypatch.setattr(settings, "dine_in_running_tab", True)`
    # and is kept as an explicit premise rather than inherited from a default.
    restaurant.dine_in_running_tab = True

    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    first = await orders.place_order(restaurant.id, ALICE)
    await carts.add_item(restaurant.id, BOB, menu["butter_naan"].id, 2)
    second = await orders.place_order(restaurant.id, BOB)

    owed, rounds = await sittings.tab(db, seated.id)

    assert [r.id for r in rounds] == [first.id, second.id]
    assert owed == first.total_paise + second.total_paise


async def test_closing_a_sitting_kills_a_legacy_unpaid_round_and_the_open_cart(
    orders, carts, db, restaurant, menu, seated
):
    """⚠️ **PORTIONS COME BACK NOW, NOT IN AN HOUR.** `place_order` reserves
    them before any money arrives, and the SLA sweeper would otherwise hold
    them for the rest of the 60-minute window — stock withheld from the next
    table for diners who have gone home.

    ⚠️ **AND THIS IS NOW THE LEGACY CASE, WHICH IS WHY IT IS STILL HERE.** A
    `pending_payment` dine-in round cannot be created after §205 — but rows
    written before it can still exist, and for those the old reasoning holds
    exactly: nobody cooked them, so cancelling costs a diner nothing and
    returns stock. `sittings.OWED` excludes `pending_payment` precisely so this
    case and a served round are told apart.
    """
    from app.models.order import OrderStatus as _Status

    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    unpaid = await orders.place_order(restaurant.id, ALICE)
    # Written as a pre-§205 row would have been, which is the only way one can
    # exist now.
    unpaid.status = _Status.pending_payment
    await db.commit()

    # And a round still being built.
    await carts.add_item(restaurant.id, BOB, menu["butter_naan"].id, 1)
    building = await carts.get_cart(restaurant.id, BOB)

    cancelled = await sittings.close(db, seated, restaurant, by_user_id=None)

    assert cancelled == 1
    await db.refresh(unpaid)
    assert unpaid.status is OrderStatus.cancelled
    assert unpaid.cancelled_by is CancelledBy.restaurant
    assert unpaid.cancellation_reason == sittings.CLOSED_UNPAID

    # ⚠️ **AND THE DINER IS TOLD THEY WERE NOT CHARGED, WITH NO NEW WORDING.**
    # `notify._money_sentence` already answers "what happened to my money" from
    # `paid_at`, so an unpaid round cancelled by a table closing says the true
    # thing for free. Asserted because the claim is diner-facing and about
    # money: a cancellation that implied a refund was coming would have people
    # watching a bank account for nothing.
    from app.orders import notify

    told = notify.for_status_change(unpaid, restaurant.name, 30)
    assert told is not None
    assert "haven't been charged" in told.body
    assert "on its way back" not in told.body
    await db.refresh(building)
    assert building.status is CartStatus.abandoned
    await db.refresh(seated)
    assert seated.closed_at is not None


async def test_closing_twice_is_a_no_op(orders, carts, db, restaurant, menu, seated):
    """Two staff will tap it. The second must not notify anybody again."""
    assert await sittings.close(db, seated, restaurant) == 0
    closed_at = (await db.get(TableSitting, seated.id)).closed_at

    assert await sittings.close(db, seated, restaurant) == 0
    assert (await db.get(TableSitting, seated.id)).closed_at == closed_at


async def test_a_closed_sitting_stops_sharing_a_cart(
    carts, db, restaurant, menu, seated
):
    """⚠️ THE SEAT IS RESOLVED FRESH ON EVERY MESSAGE, so a diner whose table
    was closed mid-conversation goes back to their own cart rather than writing
    to one nobody can check out."""
    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    await sittings.close(db, seated, restaurant)

    assert await carts.seated_at(restaurant.id, ALICE) is None
    await carts.add_item(restaurant.id, ALICE, menu["butter_naan"].id, 1)
    cart = await carts.get_cart(restaurant.id, ALICE)
    assert cart.table_sitting_id is None
    assert cart.diner_wa_id == ALICE


# ------------------------------------------------- the Flow that was not touched


def test_dine_in_changed_no_published_flow_json():
    """⚠️ **THE GUARD ON THE ONE IRREVERSIBLE ACT IN THIS REPOSITORY.**

    `onboarding/meta.ensure_order_flow` refuses to touch a PUBLISHED Flow and
    `publish-flows.yml` is a manual workflow gated on typing the word PUBLISH.
    ⚠️ Meta DOES now allow editing a published Flow — the older "cannot be
    updated" claim was checked and corrected on 2026-10-04 — but an edit returns
    the Flow to DRAFT, and a DRAFT reaches nobody without a role on the app
    (§44). So the guard stands and dine-in arrived entirely in the DATA that
    travels in each send:
    the table's name, the per-line attribution and the "eating in" wording all
    ride slots the published JSON already declares.

    These digests are the state at §188, before dine-in existed. **A failure
    here is not a broken test — it is notice that something changed a Flow's
    LAYOUT**, which means every restaurant's provisioned Flow is now out of date
    and v2's cannot be updated at all. If that is genuinely intended, the name
    constant is what gets bumped (`order_flow_v2.NAME`), a new Flow is created
    beside the old one, and this pin moves with it.

    v3's digest is its own: §187 changed one `__example__` on the collection
    screen, which is safe only because v3 is provisioned as a DRAFT and never
    auto-published (§103).

    ⚠️ **AND v3's HAS MOVED TWICE, DELIBERATELY: the MENU screen (§201), then
    its split into SECTIONS and ITEMS (§202).** Each is a new LAYOUT — the thing
    this test exists to refuse quietly — and each came with the name bump this
    docstring prescribes (`order_flow_v3.NAME`, now v3.5), which mints a new
    object beside the old one rather than editing anything. v2 and the static
    flow are untouched, which is the assertion that still matters.
    """
    import hashlib
    import json

    from app.chat import flow as flowmod
    from app.chat import order_flow_v2 as v2
    from app.chat import order_flow_v3 as v3

    def digest(payload) -> str:
        blob = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
        return hashlib.sha256(blob).hexdigest()[:16]

    assert digest(v2.flow_json()) == "c92febf157c7a3c8", "v2 is PUBLISHED"
    # v3.5 — SECTIONS and ITEMS. See the note above; the name moved with it.
    assert digest(v3.flow_json()) == "36ca84d4ffa00bb9"
    assert digest(flowmod.flow_json()) == "d5d95675cecbf4e9"


async def test_with_the_tab_off_nothing_about_dine_in_changes(
    orders, carts, db, restaurant, menu, seated, monkeypatch
):
    """⚠️ **THE GATE HAS TO MAKE THE WHOLE OF §205 INERT, NOT SOME OF IT.**

    Half of this change is worse than either end: rounds reaching the kitchen
    with no way to collect, and `close()` then refusing every table forever
    because they all owe. The switch is on the BIRTH STATUS alone, and this is
    the assertion that the rest follows from it — `OWED` excludes
    `pending_payment`, so a round born unpaid-and-invisible leaves the tab at
    zero, the refusal unarmed and the sweeper exactly as §200 built it.
    """
    from app.core.config import settings as _settings
    from app.orders import payments as pay

    monkeypatch.setattr(pay, "enabled", lambda restaurant: True)
    # §230: per restaurant now. Stated explicitly, because the column defaults
    # ON — this test is about the kitchen that charges per round.
    restaurant.dine_in_running_tab = False


    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    unpaid = await orders.place_order(restaurant.id, ALICE)

    assert unpaid.status is OrderStatus.pending_payment, "the old model, intact"
    owed, rounds = await sittings.tab(db, seated.id)
    assert (owed, rounds) == (0, []), "so nothing is owed and nothing refuses"

    cancelled = await sittings.close(db, seated, restaurant)

    assert cancelled == 1
    await db.refresh(seated)
    assert seated.closed_at is not None
