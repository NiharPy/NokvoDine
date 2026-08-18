"""The intent taxonomy and complexity tiers.

This module defines *what intents exist* and *how hard they are*. It says
nothing about which model handles them — that mapping lives in `routing.json`
so it can change without a code deploy.

Adding an intent means: add it here, add exemplars in `exemplars.py`, and map
it in `routing.json`. `validate_config()` fails loudly if the three drift apart.
"""

from __future__ import annotations

from enum import StrEnum


class Complexity(StrEnum):
    """How much reasoning an intent needs. Ordered: simple < normal < complex."""

    simple = "simple"
    normal = "normal"
    complex = "complex"


# Ordering is load-bearing — escalation walks this list, and the multi-intent
# scorer compares tiers by index.
COMPLEXITY_ORDER: tuple[Complexity, ...] = (
    Complexity.simple,
    Complexity.normal,
    Complexity.complex,
)


def complexity_rank(c: Complexity) -> int:
    """Index of a *complexity tier* (simple 0, normal 1, complex 2).

    Not model capability. Models are ordered by `capability_rank` in
    routing.json, and the two axes are deliberately independent — see the
    architecture note at the top of that file.
    """
    return COMPLEXITY_ORDER.index(c)


def escalate(c: Complexity, steps: int = 1) -> Complexity:
    """One tier harder, clamped at `complex`."""
    return COMPLEXITY_ORDER[min(complexity_rank(c) + steps, len(COMPLEXITY_ORDER) - 1)]


class Intent(StrEnum):
    """Every intent the router can emit.

    `unknown` is not a failure code — it is a real classification meaning "this
    doesn't match anything we know", and it routes to the most capable model.
    """

    # ---------------------------------------------------------- simple
    greeting = "greeting"
    restaurant_hours = "restaurant_hours"
    restaurant_location = "restaurant_location"
    menu_lookup = "menu_lookup"
    item_price = "item_price"
    item_availability = "item_availability"
    ingredient_question = "ingredient_question"
    allergen_question = "allergen_question"
    dietary_question = "dietary_question"
    order_status = "order_status"
    simple_cart_add = "simple_cart_add"
    simple_cart_remove = "simple_cart_remove"
    simple_cart_update = "simple_cart_update"
    simple_confirmation = "simple_confirmation"
    simple_cancellation_request = "simple_cancellation_request"

    # ---------------------------------------------------------- normal
    general_food_recommendation = "general_food_recommendation"
    dish_recommendation = "dish_recommendation"
    cuisine_recommendation = "cuisine_recommendation"
    personalized_recommendation = "personalized_recommendation"
    reorder_request = "reorder_request"
    multi_item_order = "multi_item_order"
    multi_constraint_recommendation = "multi_constraint_recommendation"
    restaurant_comparison = "restaurant_comparison"
    menu_comparison = "menu_comparison"
    previous_order_reference = "previous_order_reference"
    order_modification = "order_modification"
    general_restaurant_question = "general_restaurant_question"
    customer_preference_based_request = "customer_preference_based_request"

    # ---------------------------------------------------------- complex
    complex_personalized_recommendation = "complex_personalized_recommendation"
    multi_restaurant_discovery = "multi_restaurant_discovery"
    complex_multi_constraint_search = "complex_multi_constraint_search"
    complex_previous_order_analysis = "complex_previous_order_analysis"
    ambiguous_multi_intent_request = "ambiguous_multi_intent_request"
    complex_reasoning_request = "complex_reasoning_request"
    complex_planning_request = "complex_planning_request"

    # ---------------------------------------------------------- fallback
    unknown = "unknown"


# The intrinsic difficulty of each intent, independent of any model.
#
# This is the taxonomy's opinion. `routing.json` maps tiers *and* individual
# intents to models, so a tier can be re-pointed without touching this.
INTENT_COMPLEXITY: dict[Intent, Complexity] = {
    Intent.greeting: Complexity.simple,
    Intent.restaurant_hours: Complexity.simple,
    Intent.restaurant_location: Complexity.simple,
    Intent.menu_lookup: Complexity.simple,
    Intent.item_price: Complexity.simple,
    Intent.item_availability: Complexity.simple,
    Intent.ingredient_question: Complexity.simple,
    Intent.allergen_question: Complexity.simple,
    Intent.dietary_question: Complexity.simple,
    Intent.order_status: Complexity.simple,
    Intent.simple_cart_add: Complexity.simple,
    Intent.simple_cart_remove: Complexity.simple,
    Intent.simple_cart_update: Complexity.simple,
    Intent.simple_confirmation: Complexity.simple,
    Intent.simple_cancellation_request: Complexity.simple,
    Intent.general_food_recommendation: Complexity.normal,
    Intent.dish_recommendation: Complexity.normal,
    Intent.cuisine_recommendation: Complexity.normal,
    Intent.personalized_recommendation: Complexity.normal,
    Intent.reorder_request: Complexity.normal,
    Intent.multi_item_order: Complexity.normal,
    Intent.multi_constraint_recommendation: Complexity.normal,
    Intent.restaurant_comparison: Complexity.normal,
    Intent.menu_comparison: Complexity.normal,
    Intent.previous_order_reference: Complexity.normal,
    Intent.order_modification: Complexity.normal,
    Intent.general_restaurant_question: Complexity.normal,
    Intent.customer_preference_based_request: Complexity.normal,
    Intent.complex_personalized_recommendation: Complexity.complex,
    Intent.multi_restaurant_discovery: Complexity.complex,
    Intent.complex_multi_constraint_search: Complexity.complex,
    Intent.complex_previous_order_analysis: Complexity.complex,
    Intent.ambiguous_multi_intent_request: Complexity.complex,
    Intent.complex_reasoning_request: Complexity.complex,
    Intent.complex_planning_request: Complexity.complex,
    Intent.unknown: Complexity.complex,
}


def intents_by_tier(tier: Complexity) -> list[Intent]:
    return [i for i, c in INTENT_COMPLEXITY.items() if c is tier]


assert set(INTENT_COMPLEXITY) == set(Intent), (
    "every Intent needs a complexity tier: "
    f"missing {set(Intent) - set(INTENT_COMPLEXITY)}"
)
