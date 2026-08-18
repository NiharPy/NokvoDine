"""Reconciliation rules, and — more importantly — when they must stay silent.

`reconcile` is pure, so these are fast and exhaustive. Each rule gets its
observed failure from the end-to-end benchmark as a positive case, and the
adversarial neighbours that must NOT trigger it as negatives.

Rule B carries the most negatives by design: it is the only rule that can turn a
non-mutation into a mutation, so "do you have gulab jamun" staying inert is the
property that keeps the benchmark's 0% spurious-mutation result true.
"""

from __future__ import annotations

import pytest

from app.cart.commands import CartOperation
from app.cart.extract import extract_item_reference
from app.cart.reconcile import may_apply, reconcile
from app.router.taxonomy import Intent

MENU = [
    "Chicken Biryani", "Paneer Tikka", "Butter Chicken", "Dal Makhani",
    "Butter Naan", "Garlic Naan", "Gulab Jamun", "Chicken 65", "Phirni",
]


def run(intent, operation, message, cart_names=(), menu=None):
    return reconcile(
        intent,
        operation,
        message,
        extract_item_reference(message),
        list(cart_names),
        list(menu if menu is not None else MENU),
    )


# ============================================================ RULE A: add -> update
@pytest.mark.parametrize(
    "message,cart",
    [
        ("biryani 5 kar do", ["Chicken Biryani"]),
        ("butter naan 4 cheyyandi", ["Butter Naan", "Chicken Biryani"]),
        ("make it 2 butter naan", ["Butter Naan", "Chicken Biryani"]),
        ("just 1 gulab jamun", ["Gulab Jamun", "Chicken Biryani"]),
        ("i want 4 butter naan instead", ["Butter Naan", "Chicken Biryani"]),
    ],
)
def test_setting_a_quantity_on_an_item_already_in_the_cart_becomes_update(message, cart):
    """The cluster that produced WRONG carts: these added instead of setting."""
    assert run(Intent.simple_cart_add, CartOperation.add, message, cart) is (
        CartOperation.update
    )


@pytest.mark.parametrize(
    "message",
    [
        "add another chicken biryani",
        "add 2 chicken biryani",
        "ek aur chicken biryani daal do",
        "one more chicken biryani",
        "chicken biryani bhi add karo",
    ],
)
def test_an_explicit_add_stays_an_add_even_when_the_item_is_in_the_cart(message):
    """Incrementing is a real operation. Only a message with no add verb sets."""
    assert run(
        Intent.simple_cart_add, CartOperation.add, message, ["Chicken Biryani"]
    ) is CartOperation.add


def test_rule_a_does_not_fire_when_the_item_is_not_in_the_cart():
    assert run(
        Intent.simple_cart_add, CartOperation.add, "make it 2 butter naan", ["Phirni"]
    ) is CartOperation.add


def test_rule_a_does_not_fire_without_a_quantity():
    """"make the biryani" is underspecified; the pipeline asks rather than sets."""
    assert run(
        Intent.simple_cart_add, CartOperation.add, "the biryani", ["Chicken Biryani"]
    ) is CartOperation.add


# ============================================================ RULE B: none -> add
@pytest.mark.parametrize(
    "message",
    [
        "chicken biryani chahiye",
        "dal makhani chahiye",
        "butter chicken chahiye",
        "i want chicken biryani",
        "i want butter chicken",
    ],
)
def test_a_desire_for_a_named_dish_becomes_an_add(message):
    assert run(Intent.item_availability, None, message) is CartOperation.add


@pytest.mark.parametrize(
    "message",
    [
        "do you have gulab jamun",
        "gulab jamun hai kya",
        "is the butter chicken available",
        "how much is the chicken biryani",
        "chicken biryani entha",
        "do you serve dal makhani",
        "is there any phirni",
    ],
)
def test_a_question_about_a_dish_never_becomes_an_order(message):
    """The property that keeps spurious mutation at zero."""
    assert run(Intent.item_availability, None, message) is None


@pytest.mark.parametrize(
    "message",
    [
        "i dont want the gulab jamun",
        "gulab jamun nahi chahiye",
        "i do not want butter chicken",
    ],
)
def test_a_negated_desire_never_becomes_an_add(message):
    """"i dont want X" contains a desire verb and means the opposite."""
    assert run(Intent.item_availability, None, message) is not CartOperation.add


def test_rule_b_needs_exactly_one_menu_match():
    """"i want naan" is two dishes; refusing here lets the resolver ask."""
    assert run(Intent.item_availability, None, "i want naan") is None


def test_rule_b_ignores_a_dish_we_do_not_serve():
    assert run(Intent.item_availability, None, "i want mutton biryani") is None


def test_rule_b_does_not_fire_without_a_desire_verb():
    assert run(Intent.general_food_recommendation, None, "chicken biryani") is None


# ============================================================ RULE C: none -> remove
@pytest.mark.parametrize(
    "message,cart",
    [
        ("butter naan teisey", ["Butter Naan", "Chicken Biryani", "Gulab Jamun"]),
        ("gulab jamun teisey", ["Chicken Biryani", "Gulab Jamun"]),
        ("gulab jamun hata do", ["Chicken Biryani", "Gulab Jamun"]),
    ],
)
def test_a_removal_verb_naming_a_cart_line_becomes_a_remove(message, cart):
    assert run(Intent.item_availability, None, message, cart) is CartOperation.remove


def test_rule_c_does_not_fire_when_the_item_is_not_in_the_cart():
    assert run(Intent.item_price, None, "phirni teisey", ["Chicken Biryani"]) is None


def test_rule_c_does_not_fire_on_an_ambiguous_cart_reference():
    """"remove the naan" with two naans must reach the resolver and be asked."""
    assert run(
        Intent.item_availability, None, "naan teisey", ["Butter Naan", "Garlic Naan"]
    ) is None


# ============================================================ RULE D: cancel -> remove
@pytest.mark.parametrize(
    "message",
    ["cancel the butter naan", "i changed my mind about the gulab jamun"],
)
def test_cancelling_a_named_cart_item_is_a_removal(message):
    assert run(
        Intent.simple_cancellation_request,
        None,
        message,
        ["Butter Naan", "Chicken Biryani", "Gulab Jamun"],
    ) is CartOperation.remove


@pytest.mark.parametrize("message", ["cancel my order", "cancel it", "order cancel karo"])
def test_cancelling_the_order_stays_unsupported(message):
    """No cart line named — this is an ORDER cancellation, which needs OrderService."""
    assert run(
        Intent.simple_cancellation_request, None, message, ["Chicken Biryani"]
    ) is None


def test_rule_d_does_not_fire_on_an_ambiguous_cart_reference():
    assert run(
        Intent.simple_cancellation_request,
        None,
        "cancel the naan",
        ["Butter Naan", "Garlic Naan"],
    ) is None


# ============================================================ the pre-check
def test_may_apply_skips_the_database_for_an_ordinary_question():
    """A question with no marker must not cost a cart lookup."""
    assert may_apply("how much is the biryani", Intent.item_price, None) is False
    assert may_apply("whats on the menu", Intent.menu_lookup, None) is False
    assert may_apply("hi", Intent.greeting, None) is False


def test_may_apply_engages_where_a_rule_could_fire():
    assert may_apply("chicken biryani chahiye", Intent.item_availability, None) is True
    assert may_apply("butter naan teisey", Intent.item_availability, None) is True
    assert may_apply("cancel the naan", Intent.simple_cancellation_request, None) is True
    assert may_apply("add 2 biryani", Intent.simple_cart_add, CartOperation.add) is True


def test_reconcile_never_invents_an_operation_for_an_unrelated_intent():
    """A greeting or recommendation has no cart operation, marker or not."""
    for intent in (Intent.greeting, Intent.menu_lookup, Intent.dish_recommendation):
        assert run(intent, None, "hello there") is None


def test_an_already_correct_operation_is_left_alone():
    for operation in (CartOperation.update, CartOperation.remove):
        assert run(Intent.simple_cart_update, operation, "make it 3") is operation


# ------------------------------------ caught by the end-to-end run, not units
def test_a_dish_with_a_number_in_its_name_does_not_hijack_a_cart_line():
    """"chicken 65 chahiye" set Chicken Biryani to 65 in the cart.

    Rule A matched the reference against cart names alone. `_match` drops a
    number that no candidate name contains, so "65" vanished, "chicken"
    subsetted into "Chicken Biryani", and a new-dish order became a quantity
    change on a different dish. Resolving against the menu first keeps "65".
    """
    assert run(
        Intent.simple_cart_add, CartOperation.add, "chicken 65 chahiye",
        ["Chicken Biryani"],
    ) is CartOperation.add


def test_rule_a_still_fires_when_the_named_dish_really_is_in_the_cart():
    assert run(
        Intent.simple_cart_add, CartOperation.add, "chicken 65 ko 3 kar do",
        ["Chicken 65", "Chicken Biryani"],
    ) is CartOperation.update


def test_rule_a_needs_an_unambiguous_menu_match():
    """"make the naan 2" names two dishes; the resolver must ask, not Rule A."""
    assert run(
        Intent.simple_cart_add, CartOperation.add, "naan 2 kar do",
        ["Butter Naan", "Garlic Naan"],
    ) is CartOperation.add


def test_a_reference_that_is_only_a_quantity_matches_nothing():
    """"reduce it to 1" emptied a one-line cart.

    Its reference reduced to {"1"}; the numeric rule then stripped that too,
    and an empty token set is a subset of every candidate name — so it matched
    everything, looked unambiguous with one line, and Rule D deleted it. No
    tokens means no evidence.
    """
    assert run(
        Intent.simple_cancellation_request, None, "reduce it to 1", ["Chicken Biryani"]
    ) is None
    assert run(
        Intent.simple_cancellation_request, None, "make it 2", ["Chicken Biryani"]
    ) is None


def test_clearing_the_cart_survives_a_cancellation_label():
    """"clear my cart" is sometimes labelled simple_cancellation_request.

    Without this the clear path is unreachable on that label and a confirmed
    clear reported NOT_SUPPORTED. It still goes through the confirmation gate.
    """
    for message in ["clear my cart", "empty the cart", "sab hata do"]:
        assert run(
            Intent.simple_cancellation_request, None, message, ["Chicken Biryani"]
        ) is CartOperation.remove


def test_cancelling_an_order_is_still_not_a_cart_clear():
    assert run(
        Intent.simple_cancellation_request, None, "cancel my order", ["Chicken Biryani"]
    ) is None
