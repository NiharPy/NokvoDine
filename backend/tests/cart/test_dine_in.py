"""Dine-in: one cart for a table, and a fee charged once a sitting.

⚠️ **THE TWO TESTS THAT MATTER MOST ARE
`test_two_diners_ordering_the_same_dish_are_two_lines` AND
`test_a_second_round_is_charged_no_fee`.**

The first is the one widening `uq_cart_line` was for, and the constraint alone
does not deliver it: `add_item`'s lookup is what finds a line to increment, and
without the diner in its WHERE it merges Bob's biryani into Alice's — one line,
one charge, one plate for a table expecting two, and nothing raised anywhere.

The second is the fee. ₹5 is per SITTING, not per round, so a table ordering
starters then mains then dessert owes ₹5 and not ₹15. `calculate_totals` reads
`TableSitting.fee_charged_order_id` and `place_order` stamps it in the same
transaction — a test that only ever placed one round would pass against a fee
charged every time.
"""

from __future__ import annotations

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


async def test_closing_a_sitting_kills_an_unpaid_round_and_the_open_cart(
    orders, carts, db, restaurant, menu, seated
):
    """⚠️ **PORTIONS COME BACK NOW, NOT IN AN HOUR.** `place_order` reserves
    them before any money arrives, and the SLA sweeper would otherwise hold
    them for the rest of the 60-minute window — stock withheld from the next
    table for diners who have gone home."""
    from app.orders import payments as pay

    monkeyed = pay.enabled
    pay.enabled = lambda restaurant: True  # born pending_payment
    try:
        await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
        unpaid = await orders.place_order(restaurant.id, ALICE)
        assert unpaid.status is OrderStatus.pending_payment
    finally:
        pay.enabled = monkeyed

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
