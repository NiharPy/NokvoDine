"""Pipeline integration: intent in, database state out.

Nothing between the intent and Postgres is mocked — extraction, resolution,
validation and the executor all run. Only `IntentRouter` is supplied directly,
because these tests are about what happens *after* classification and the router
already has its own 1,500-case benchmark.

The transactional-safety section is the important half. It asserts the negative
space: the set of messages that must leave the cart untouched.
"""

from __future__ import annotations

import pytest
from sqlalchemy import func, select

from app.cart.pipeline import CartPipeline, Effect
from app.cart.service import DELIVERY_PLATFORM_FEE_PAISE, CartService
from app.models.cart import CartItem
from app.router.schemas import RoutingDecision
from app.router.taxonomy import Complexity, Intent

from .conftest import DINER


@pytest.fixture
def svc(db):
    return CartService(db)


@pytest.fixture
def pipeline(db):
    return CartPipeline(db)


def decision(intent: Intent, confidence: float = 0.95) -> RoutingDecision:
    """A routing decision as the real router would emit it."""
    return RoutingDecision(
        intent=intent,
        model="mistral-small",
        confidence=confidence,
        complexity=Complexity.simple,
        intents=[intent],
        language="en",
        source="llm",
    )


async def _lines(db) -> int:
    return (await db.execute(select(func.count()).select_from(CartItem))).scalar()


async def run(pipeline, intent, message, restaurant, **kw):
    return await pipeline.handle(
        decision(intent), message, restaurant.id, DINER, **kw
    )


# ------------------------------------------------------------------ mutations
async def test_add_creates_the_line_in_the_database(
    pipeline, svc, db, restaurant, menu
):
    out = await run(pipeline, Intent.simple_cart_add, "add 2 chicken biryani", restaurant)
    assert out.effect is Effect.mutated

    cart = await svc.get_cart(restaurant.id, DINER)
    assert len(cart.items) == 1
    assert cart.items[0].quantity == 2
    assert cart.items[0].menu_item_id == menu["chicken_biryani"].id
    # Price came from the menu, not from anything in the message.
    assert cart.items[0].unit_price_paise == 32000


async def test_the_case_the_router_benchmark_exposed(pipeline, svc, restaurant, menu):
    """Cart: Chicken Biryani x3. "make it one" -> x1."""
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)

    out = await run(pipeline, Intent.simple_cart_update, "make it one", restaurant)
    assert out.effect is Effect.mutated

    cart = await svc.get_cart(restaurant.id, DINER)
    assert cart.items[0].quantity == 1


async def test_remove_named_item_leaves_the_rest(pipeline, svc, restaurant, menu):
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)
    await svc.add_item(restaurant.id, DINER, menu["butter_naan"].id, 2)

    out = await run(pipeline, Intent.simple_cart_remove, "remove the naan", restaurant)
    assert out.effect is Effect.mutated

    cart = await svc.get_cart(restaurant.id, DINER)
    assert [i.menu_item_id for i in cart.items] == [menu["chicken_biryani"].id]
    assert cart.items[0].quantity == 3


async def test_totals_are_returned_with_every_mutation(pipeline, restaurant, menu):
    out = await run(pipeline, Intent.simple_cart_add, "add 1 chicken biryani", restaurant)
    assert out.totals is not None
    assert out.totals.subtotal_paise == 32000
    assert out.totals.tax_paise == 1600
    # No delivery in the total: the kitchen charges by the kilometre and a cart
    # has no address to measure to (README §146).
    assert out.totals.total_paise == 32000 + 1600 + DELIVERY_PLATFORM_FEE_PAISE
    assert out.totals.delivery_per_km_paise == 1000


# --------------------------------------------------- ambiguity must not mutate
async def test_ambiguous_update_does_not_mutate(pipeline, svc, db, restaurant, menu):
    """Two biryanis, "make it one" — the headline safety case."""
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)
    await svc.add_item(restaurant.id, DINER, menu["mutton_biryani"].id, 2)

    out = await run(pipeline, Intent.simple_cart_update, "make it one", restaurant)
    assert out.effect is Effect.needs_clarification
    assert out.command is None
    assert sorted(out.candidates) == ["Chicken Biryani", "Mutton Biryani"]

    cart = await svc.get_cart(restaurant.id, DINER)
    assert sorted(i.quantity for i in cart.items) == [2, 3], "nothing may have changed"


async def test_ambiguous_removal_does_not_mutate(pipeline, svc, restaurant, menu):
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    await svc.add_item(restaurant.id, DINER, menu["mutton_biryani"].id, 1)

    out = await run(pipeline, Intent.simple_cart_remove, "remove biryani", restaurant)
    assert out.effect is Effect.needs_clarification

    cart = await svc.get_cart(restaurant.id, DINER)
    assert len(cart.items) == 2


async def test_update_without_a_quantity_asks(pipeline, svc, restaurant, menu):
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)
    out = await run(pipeline, Intent.simple_cart_update, "change it", restaurant)
    assert out.effect is Effect.needs_clarification

    cart = await svc.get_cart(restaurant.id, DINER)
    assert cart.items[0].quantity == 3


async def test_adding_an_unknown_dish_does_not_mutate(pipeline, db, restaurant, menu):
    out = await run(pipeline, Intent.simple_cart_add, "add sushi", restaurant)
    assert out.effect is Effect.needs_clarification
    assert await _lines(db) == 0


# ------------------------------------------------------ destructive operations
async def test_clear_requires_confirmation(pipeline, svc, restaurant, menu):
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)

    out = await run(pipeline, Intent.simple_cart_remove, "clear my cart", restaurant)
    assert out.effect is Effect.needs_confirmation

    cart = await svc.get_cart(restaurant.id, DINER)
    assert len(cart.items) == 1, "unconfirmed clear must not empty the cart"


async def test_clear_executes_once_confirmed(pipeline, svc, restaurant, menu):
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    await svc.add_item(restaurant.id, DINER, menu["coke"].id, 2)

    out = await run(
        pipeline, Intent.simple_cart_remove, "clear my cart", restaurant, confirmed=True
    )
    assert out.effect is Effect.mutated

    cart = await svc.get_cart(restaurant.id, DINER)
    assert cart.items == []


# ------------------------------------------------- questions never mutate (E)
NON_MUTATING = [
    (Intent.item_price, "how much is the biryani"),
    (Intent.item_availability, "do you have mutton biryani"),
    (Intent.menu_lookup, "whats on the menu"),
    (Intent.general_food_recommendation, "what should i eat"),
    (Intent.dish_recommendation, "whats your best dish"),
    (Intent.ingredient_question, "whats in the biryani"),
    (Intent.allergen_question, "does this have nuts"),
    (Intent.dietary_question, "is this vegetarian"),
    (Intent.restaurant_hours, "what time do you close"),
    (Intent.restaurant_location, "where are you"),
    (Intent.greeting, "hi"),
    (Intent.order_status, "where is my order"),
    (Intent.simple_confirmation, "yes"),
    (Intent.unknown, "do that thing"),
    (Intent.general_restaurant_question, "is there parking"),
    (Intent.menu_comparison, "which is spicier"),
    (Intent.complex_reasoning_request, "whats the cheapest way to feed 4"),
]


@pytest.mark.parametrize("intent,message", NON_MUTATING)
async def test_non_transactional_intents_never_touch_the_cart(
    pipeline, svc, db, restaurant, menu, intent, message
):
    """The negative space. A question must not be able to change a cart."""
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)
    before = await _lines(db)

    out = await pipeline.handle(decision(intent), message, restaurant.id, DINER)
    assert out.effect is not Effect.mutated
    assert out.command is None

    cart = await svc.get_cart(restaurant.id, DINER)
    assert await _lines(db) == before
    assert cart.items[0].quantity == 3


@pytest.mark.parametrize(
    "intent",
    [
        Intent.simple_cancellation_request,
        Intent.reorder_request,
        Intent.order_modification,
    ],
)
async def test_order_level_intents_never_become_cart_operations_here(
    pipeline, svc, restaurant, menu, intent
):
    """These moved to `app/orders/lifecycle.py` on 2026-08-18, dispatched in
    `app/api/diner.py` before this pipeline runs.

    The guarantee that has to survive that move is the one `app/cart/intents.py`
    has always made: even if one of them reaches this layer, it must not mutate
    the cart. "Cancel my order" silently emptying a cart while the real order
    stood is the exact failure the separation exists to prevent.
    """
    from app.cart.intents import ORDER_LEVEL, operation_for

    assert intent in ORDER_LEVEL
    assert operation_for(intent) is None, "an order intent gained a cart operation"

    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)
    before = await _lines(db_of(svc))

    out = await pipeline.handle(
        decision(intent), "cancel my order", restaurant.id, DINER
    )
    assert out.effect is not Effect.mutated

    cart = await svc.get_cart(restaurant.id, DINER)
    assert cart.items[0].quantity == 3, "the cart was changed by an order intent"
    assert await _lines(db_of(svc)) == before


def db_of(service):
    """The session a CartService is holding, for the line-count helper."""
    return service._db


# ------------------------------------------------------------ session memory
async def test_memory_makes_the_next_pronoun_resolvable(
    pipeline, svc, restaurant, menu
):
    """add coke -> add another one -> the second add means another coke."""
    await run(pipeline, Intent.simple_cart_add, "add a coke", restaurant)
    out = await run(pipeline, Intent.simple_cart_add, "add another one", restaurant)
    assert out.effect is Effect.mutated

    cart = await svc.get_cart(restaurant.id, DINER)
    assert len(cart.items) == 1
    assert cart.items[0].quantity == 2


async def test_memory_is_not_written_when_nothing_happened(
    pipeline, svc, db, restaurant, menu
):
    """A refused command must not leave a referent behind for the next message."""
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    await svc.add_item(restaurant.id, DINER, menu["mutton_biryani"].id, 1)

    await run(pipeline, Intent.simple_cart_remove, "remove biryani", restaurant)

    from app.models.messaging import DinerSession

    session = (
        await db.execute(select(DinerSession).where(DinerSession.diner_wa_id == DINER))
    ).scalar_one_or_none()
    assert session is None or session.last_referenced_menu_item_id is None


# ------------------------------------------------------- reconcile Rule E
#
# `order_modification` covers two unrelated things. The commoner by far is a
# CART edit the classifier mislabelled, and Rule E corrects it from cart state
# before the order layer is ever reached. The two tests that matter are the two
# directions: it must fire when the dish is in the cart, and must NOT fire when
# it isn't — otherwise a genuine order edit becomes a silent cart mutation.


async def test_rule_e_corrects_a_cart_edit_wearing_the_order_label(
    pipeline, svc, restaurant, menu
):
    """The 213-case benchmark's `update-multi-3`: "change the gulab jamun to 1"
    was classified `order_modification` and dropped as unsupported, while the
    diner plainly meant the cart in front of them."""
    await svc.add_item(restaurant.id, DINER, menu["gulab_jamun"].id, 3)

    out = await pipeline.handle(
        decision(Intent.order_modification),
        "change the gulab jamun to 1",
        restaurant.id,
        DINER,
    )
    assert out.effect is Effect.mutated
    assert out.corrected_from is Intent.order_modification

    cart = await svc.get_cart(restaurant.id, DINER)
    assert cart.items[0].quantity == 1


async def test_rule_e_does_not_fire_when_the_dish_is_not_in_the_cart(
    pipeline, svc, restaurant, menu
):
    """The safety half, and the more important one.

    Cart membership is the whole discriminator. Without this guard, "change the
    gulab jamun to 1" about a PLACED order would silently mutate an unrelated
    cart — turning a refusal into a wrong action.
    """
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 2)

    out = await pipeline.handle(
        decision(Intent.order_modification),
        "change the gulab jamun to 1",
        restaurant.id,
        DINER,
    )
    assert out.effect is not Effect.mutated

    cart = await svc.get_cart(restaurant.id, DINER)
    assert [(i.menu_item_id, i.quantity) for i in cart.items] == [
        (menu["chicken_biryani"].id, 2)
    ]


async def test_rule_e_needs_a_quantity(pipeline, svc, restaurant, menu):
    """"Can I change my order" names no dish and no number. It is a real
    question about a real order, and must reach the order layer intact."""
    await svc.add_item(restaurant.id, DINER, menu["gulab_jamun"].id, 3)

    out = await pipeline.handle(
        decision(Intent.order_modification), "can I change my order", restaurant.id, DINER
    )
    assert out.effect is not Effect.mutated

    cart = await svc.get_cart(restaurant.id, DINER)
    assert cart.items[0].quantity == 3
