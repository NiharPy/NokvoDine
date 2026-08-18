"""ReferentResolver behaviour, especially its refusals.

The success cases are easy and the refusals are the point. Every "must not
guess" test here corresponds to a way the system could tell a diner that
something happened to their order that did not happen.
"""

from __future__ import annotations

import pytest

from app.cart.commands import CartOperation, CartProposal
from app.cart.resolver import Outcome, ReferentResolver
from app.cart.service import CartService
from app.models.messaging import DinerSession

from .conftest import DINER


@pytest.fixture
def svc(db):
    return CartService(db)


@pytest.fixture
def resolver(db):
    return ReferentResolver(db)


async def _resolve(resolver, svc, restaurant, operation, reference, quantity=None):
    cart = await svc.get_cart(restaurant.id, DINER)
    proposal = CartProposal(
        operation=operation, item_reference=reference, quantity=quantity
    )
    return await resolver.resolve(proposal, restaurant.id, DINER, cart)


# ------------------------------------------------- the case the router proved
async def test_make_it_one_with_a_single_cart_line_resolves(
    resolver, svc, restaurant, menu
):
    """The exact failure from the v5 benchmark: "make it one" is not unknown."""
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)

    r = await _resolve(resolver, svc, restaurant, CartOperation.update, "it", 1)
    assert r.outcome is Outcome.resolved
    assert r.item_name == "Chicken Biryani"
    assert r.strategy == "only_line_in_cart"


async def test_make_it_one_with_two_cart_lines_refuses(
    resolver, svc, restaurant, menu
):
    """Two biryanis, "make it one" — there is no correct answer, so do not pick."""
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)
    await svc.add_item(restaurant.id, DINER, menu["mutton_biryani"].id, 2)

    r = await _resolve(resolver, svc, restaurant, CartOperation.update, "it", 1)
    assert r.outcome is Outcome.ambiguous
    assert r.cart_item_id is None
    assert sorted(r.candidates) == ["Chicken Biryani", "Mutton Biryani"]


@pytest.mark.parametrize(
    "pronoun", ["it", "that", "that one", "this", "wo", "adi", "అది", "वो", "same"]
)
async def test_pronouns_in_every_supported_language_behave_the_same(
    resolver, svc, restaurant, menu, pronoun
):
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)
    r = await _resolve(resolver, svc, restaurant, CartOperation.update, pronoun, 1)
    assert r.outcome is Outcome.resolved, f"{pronoun!r} should resolve like 'it'"


async def test_no_reference_at_all_is_treated_as_a_pronoun(
    resolver, svc, restaurant, menu
):
    """"make it one" often arrives with no extractable item at all."""
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)
    r = await _resolve(resolver, svc, restaurant, CartOperation.update, None, 1)
    assert r.outcome is Outcome.resolved


# ------------------------------------------------------------- named removals
async def test_remove_the_naan_picks_the_naan(resolver, svc, restaurant, menu):
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)
    naan = await svc.add_item(restaurant.id, DINER, menu["butter_naan"].id, 2)

    r = await _resolve(resolver, svc, restaurant, CartOperation.remove, "the naan")
    assert r.outcome is Outcome.resolved
    assert r.cart_item_id == naan.id


async def test_remove_biryani_is_ambiguous_when_two_biryanis_are_in_the_cart(
    resolver, svc, restaurant, menu
):
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    await svc.add_item(restaurant.id, DINER, menu["mutton_biryani"].id, 1)

    r = await _resolve(resolver, svc, restaurant, CartOperation.remove, "biryani")
    assert r.outcome is Outcome.ambiguous
    assert len(r.candidates) == 2


async def test_remove_biryani_resolves_when_only_one_biryani_is_present(
    resolver, svc, restaurant, menu
):
    chicken = await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    await svc.add_item(restaurant.id, DINER, menu["coke"].id, 1)

    r = await _resolve(resolver, svc, restaurant, CartOperation.remove, "biryani")
    assert r.outcome is Outcome.resolved
    assert r.cart_item_id == chicken.id


async def test_a_specific_name_beats_the_ambiguous_word(resolver, svc, restaurant, menu):
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    mutton = await svc.add_item(restaurant.id, DINER, menu["mutton_biryani"].id, 1)

    r = await _resolve(resolver, svc, restaurant, CartOperation.remove, "mutton biryani")
    assert r.outcome is Outcome.resolved
    assert r.cart_item_id == mutton.id


async def test_naming_something_not_in_the_cart_is_not_found(
    resolver, svc, restaurant, menu
):
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    r = await _resolve(resolver, svc, restaurant, CartOperation.remove, "gulab jamun")
    assert r.outcome is Outcome.not_found


async def test_removing_from_an_empty_cart_says_so(resolver, svc, restaurant, menu):
    r = await _resolve(resolver, svc, restaurant, CartOperation.remove, "naan")
    assert r.outcome is Outcome.empty_cart


async def test_a_reference_of_only_stopwords_resolves_nothing(
    resolver, svc, restaurant, menu
):
    """"remove the" must not match the first line by accident."""
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    await svc.add_item(restaurant.id, DINER, menu["coke"].id, 1)
    r = await _resolve(resolver, svc, restaurant, CartOperation.remove, "the")
    assert r.outcome is Outcome.ambiguous


# ----------------------------------------------------------------------- adds
async def test_add_resolves_against_the_menu_not_the_cart(
    resolver, svc, restaurant, menu
):
    r = await _resolve(resolver, svc, restaurant, CartOperation.add, "paneer tikka", 2)
    assert r.outcome is Outcome.resolved
    assert r.menu_item_id == menu["paneer_tikka"].id
    assert r.cart_item_id is None


async def test_add_of_an_unknown_dish_is_not_found(resolver, svc, restaurant, menu):
    r = await _resolve(resolver, svc, restaurant, CartOperation.add, "sushi", 1)
    assert r.outcome is Outcome.not_found


async def test_add_biryani_is_ambiguous_across_two_menu_biryanis(
    resolver, svc, restaurant, menu
):
    r = await _resolve(resolver, svc, restaurant, CartOperation.add, "biryani", 1)
    assert r.outcome is Outcome.ambiguous
    assert len(r.candidates) == 2


async def test_add_another_one_uses_session_memory(
    resolver, svc, db, restaurant, menu
):
    """"add another one" after adding a coke means another coke."""
    db.add(
        DinerSession(
            restaurant_id=restaurant.id,
            diner_wa_id=DINER,
            last_added_menu_item_id=menu["coke"].id,
        )
    )
    await db.commit()

    r = await _resolve(resolver, svc, restaurant, CartOperation.add, "another one", 1)
    assert r.outcome is Outcome.resolved
    assert r.menu_item_id == menu["coke"].id
    assert r.strategy == "session_memory"


async def test_add_another_one_with_no_memory_refuses(resolver, svc, restaurant, menu):
    r = await _resolve(resolver, svc, restaurant, CartOperation.add, "it", 1)
    assert r.outcome is Outcome.not_found


# -------------------------------------------------------------------- memory
async def test_session_memory_breaks_a_two_line_tie(resolver, svc, db, restaurant, menu):
    """Memory resolves "it" only because it narrows to exactly one line."""
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)
    await svc.add_item(restaurant.id, DINER, menu["mutton_biryani"].id, 2)
    db.add(
        DinerSession(
            restaurant_id=restaurant.id,
            diner_wa_id=DINER,
            last_referenced_menu_item_id=menu["mutton_biryani"].id,
        )
    )
    await db.commit()

    r = await _resolve(resolver, svc, restaurant, CartOperation.update, "it", 1)
    assert r.outcome is Outcome.resolved
    assert r.menu_item_id == menu["mutton_biryani"].id
    assert r.strategy == "session_memory"


async def test_stale_memory_pointing_outside_the_cart_stays_ambiguous(
    resolver, svc, db, restaurant, menu
):
    """Memory must never resolve to something that is not in the cart."""
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)
    await svc.add_item(restaurant.id, DINER, menu["mutton_biryani"].id, 2)
    db.add(
        DinerSession(
            restaurant_id=restaurant.id,
            diner_wa_id=DINER,
            last_referenced_menu_item_id=menu["gulab_jamun"].id,  # not in cart
        )
    )
    await db.commit()

    r = await _resolve(resolver, svc, restaurant, CartOperation.update, "it", 1)
    assert r.outcome is Outcome.ambiguous


async def test_an_explicit_name_overrides_session_memory(
    resolver, svc, db, restaurant, menu
):
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)
    naan = await svc.add_item(restaurant.id, DINER, menu["butter_naan"].id, 2)
    db.add(
        DinerSession(
            restaurant_id=restaurant.id,
            diner_wa_id=DINER,
            last_referenced_menu_item_id=menu["chicken_biryani"].id,
        )
    )
    await db.commit()

    r = await _resolve(resolver, svc, restaurant, CartOperation.remove, "naan")
    assert r.cart_item_id == naan.id, "the words the diner used win over memory"


# ------------------------------------------------------------------- matching
async def test_matching_ignores_case_and_punctuation(resolver, svc, restaurant, menu):
    naan = await svc.add_item(restaurant.id, DINER, menu["butter_naan"].id, 1)
    await svc.add_item(restaurant.id, DINER, menu["coke"].id, 1)
    r = await _resolve(resolver, svc, restaurant, CartOperation.remove, "BUTTER, naan!")
    assert r.cart_item_id == naan.id


async def test_unavailable_items_are_not_addable(resolver, svc, db, restaurant, menu):
    menu["paneer_tikka"].available = False
    await db.commit()
    r = await _resolve(resolver, svc, restaurant, CartOperation.add, "paneer tikka", 1)
    assert r.outcome is Outcome.not_found, "an unavailable dish is not a candidate"


# ------------------------------------- caught by end-to-end, not by unit tests
async def test_an_unavailable_dish_is_never_substituted(resolver, svc, restaurant, menu):
    """"mutton biryani" on a menu with only chicken biryani must NOT match it.

    The resolver used to accept any word overlap, so the shared word "biryani"
    silently added the wrong dish. Refusing is the only safe answer: the diner
    named something we do not serve.
    """
    r = await _resolve(resolver, svc, restaurant, CartOperation.add, "sushi biryani", 1)
    assert r.outcome is Outcome.not_found


async def test_partial_overlap_does_not_remove_the_wrong_line(
    resolver, svc, restaurant, menu
):
    await svc.add_item(restaurant.id, DINER, menu["butter_naan"].id, 1)
    r = await _resolve(resolver, svc, restaurant, CartOperation.remove, "garlic naan")
    assert r.outcome is Outcome.not_found, "garlic naan is not butter naan"


async def test_a_narrowing_word_still_matches_within_the_name(
    resolver, svc, restaurant, menu
):
    """"naan" ⊆ "Butter Naan" is still a match — only the overlap pass is gone."""
    naan = await svc.add_item(restaurant.id, DINER, menu["butter_naan"].id, 1)
    await svc.add_item(restaurant.id, DINER, menu["coke"].id, 1)
    r = await _resolve(resolver, svc, restaurant, CartOperation.remove, "naan")
    assert r.cart_item_id == naan.id


def test_no_stopword_is_a_dish_word():
    """A stopword that is also part of a dish name silently erases that dish.

    "dal" was in the list as the Hindi verb "daal do" and is also Dal Makhani,
    so "remove the dal" reduced to no tokens and became an ambiguous reference
    instead of a match. This asserts against the real menu the demo ships.
    """
    import json
    from pathlib import Path

    from app.cart.resolver import _STOPWORDS, _fold

    menu_file = Path(__file__).resolve().parents[3] / "menu.json"
    if not menu_file.exists():
        pytest.skip("menu.json not present")

    words: set[str] = set()
    for category in json.loads(menu_file.read_text())["categories"]:
        for item in category["items"]:
            words |= set(_fold(item["name"]).split())

    clash = words & _STOPWORDS
    assert not clash, f"these stopwords are also dish words: {clash}"


@pytest.mark.parametrize("message_ref", ["it 3", "3", "to 2", "1"])
async def test_a_digits_only_reference_uses_the_pronoun_ladder(
    resolver, svc, restaurant, menu, message_ref
):
    """"make it 3" leaves the reference "it 3" -> {"3"} after stopwords.

    That is non-empty, so it took the name-matching path and matched nothing.
    Digits name no dish, so these must resolve the way a bare pronoun does.
    """
    await svc.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 5)
    r = await _resolve(resolver, svc, restaurant, CartOperation.update, message_ref, 3)
    assert r.outcome is Outcome.resolved
    assert r.strategy == "only_line_in_cart"


# ------------------------------- transliteration, found by a real WhatsApp test
@pytest.mark.parametrize(
    "reference",
    ["chicken biriyani", "chiken biryani", "chicken biryanni", "chickn biriyani"],
)
async def test_spelling_variants_of_a_dish_still_resolve(
    resolver, svc, restaurant, menu, reference
):
    """"chicken biriyani cart ki add cheyi" failed on a live WhatsApp message.

    One letter — biriyani vs biryani — and the exact-token matcher refused. For
    Indic-language diners this spelling variance is the norm, not the exception.
    """
    r = await _resolve(resolver, svc, restaurant, CartOperation.add, reference, 1)
    assert r.outcome is Outcome.resolved
    assert r.menu_item_id == menu["chicken_biryani"].id


async def test_fuzzy_matching_still_refuses_a_dish_we_do_not_serve(
    resolver, svc, restaurant, menu
):
    """The property the whole fuzzy pass is built around not breaking.

    Every reference token must still find a match; only the exact-equality
    requirement is relaxed. "mutton" resembles nothing on the menu, so this
    refuses exactly as it did before — which is what stopped a diner being
    handed Chicken Biryani when they asked for mutton.
    """
    for reference in ("prawn biryani", "sushi", "fish curry", "lamb tikka"):
        r = await _resolve(resolver, svc, restaurant, CartOperation.add, reference, 1)
        assert r.outcome is not Outcome.resolved, f"{reference!r} must not resolve"

    # And the sharper version: this fixture DOES serve Mutton Biryani, so the
    # requirement is not "refuse" but "resolve to the right one". Fuzzy matching
    # must not let "mutton" drift onto "chicken" just because "biryani" matched.
    r = await _resolve(resolver, svc, restaurant, CartOperation.add, "mutton biryani", 1)
    assert r.outcome is Outcome.resolved
    assert r.menu_item_id == menu["mutton_biryani"].id, "mutton must not become chicken"

    r = await _resolve(resolver, svc, restaurant, CartOperation.add, "muton biriyani", 1)
    assert r.menu_item_id == menu["mutton_biryani"].id, (
        "a misspelled mutton biryani is still mutton, not chicken"
    )


async def test_a_spelling_variant_of_an_ambiguous_word_is_still_ambiguous(
    resolver, svc, restaurant, menu
):
    """Fuzzy must not collapse ambiguity into a confident wrong answer."""
    r = await _resolve(resolver, svc, restaurant, CartOperation.add, "biriyani", 1)
    assert r.outcome is Outcome.ambiguous
    assert len(r.candidates) == 2


def test_the_similarity_threshold_separates_this_menu():
    """The threshold is a property of the menu's words, so assert it against them.

    Adding a dish whose name is close to another's would narrow the gap between
    "same word, different spelling" and "different word", and this fails loudly
    rather than letting the resolver quietly start substituting dishes.
    """
    import difflib
    import itertools
    import json
    from pathlib import Path

    from app.cart.resolver import _MIN_FUZZY_LENGTH, _SIMILAR_ENOUGH, _fold

    menu_file = Path(__file__).resolve().parents[3] / "menu.json"
    if not menu_file.exists():
        pytest.skip("menu.json not present")

    words = set()
    for category in json.loads(menu_file.read_text())["categories"]:
        for item in category["items"]:
            words |= {w for w in _fold(item["name"]).split()
                      if len(w) >= _MIN_FUZZY_LENGTH}

    worst = max(
        (difflib.SequenceMatcher(None, a, b).ratio(), a, b)
        for a, b in itertools.combinations(sorted(words), 2)
    )
    assert worst[0] < _SIMILAR_ENOUGH, (
        f"{worst[1]!r} and {worst[2]!r} score {worst[0]:.3f}, at or above the "
        f"{_SIMILAR_ENOUGH} threshold — the resolver would treat two different "
        f"dishes as spellings of each other"
    )
