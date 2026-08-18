"""The closed vocabulary and the menu mapping.

The vocabulary is what makes an invented concept unrepresentable rather than
merely forbidden — the same move `app/cart/commands.py` makes for prices and
menu ids. These tests hold that line, and check the mapping actually derives the
allergen profile that suppression depends on.
"""

from __future__ import annotations

import pytest

from app.models.taste import NodeType
from app.taste.mapper import price_bands, taste_edges_for
from app.taste.vocabulary import (
    ALIASES,
    ALLERGEN_KEYS,
    IMPLICATIONS,
    VOCABULARY,
    normalize_surface,
    resolve,
)


# ------------------------------------------------------------- vocabulary
def test_every_alias_points_at_a_real_node():
    """Also asserted at import; repeated here so a failure names itself."""
    unknown = {s: k for s, k in ALIASES.items() if k not in VOCABULARY}
    assert not unknown


def test_no_surface_form_is_both_a_key_and_an_alias():
    """`resolve()` checks keys first, so an alias shadowed by a key is dead
    code that silently never fires."""
    assert not (set(ALIASES) & set(VOCABULARY))


def test_every_implication_endpoint_exists():
    missing = [
        (a, b) for a, b, _r, _w in IMPLICATIONS
        if a not in VOCABULARY or b not in VOCABULARY
    ]
    assert not missing


def test_unknown_input_resolves_to_none():
    """The whole safety property in one assertion."""
    for surface in ("unicorn tikka", "", "   ", "asdfgh", "🍕🍕🍕", None):
        assert resolve(surface) is None


@pytest.mark.parametrize(
    "surface,expected",
    [
        ("Paneer", "paneer"),
        ("PANEER", "paneer"),
        ("  paneer  ", "paneer"),
        ("panner", "paneer"),
        ("cottage cheese", "paneer"),
        ("पनीर", "paneer"),
        ("పనీర్", "paneer"),
        ("biriyani", "biryani"),
        ("బిర్యానీ", "biryani"),
        ("high protein", "high-protein"),
        ("high-protein", "high-protein"),
        ("slow cooked", "slow-cooked"),
        ("dum cooked", "slow-cooked"),
        ("refined flour", "wheat"),
        ("Green Chillies", "green-chilli"),
    ],
)
def test_surface_forms_fold_onto_canonical_keys(surface, expected):
    assert resolve(surface) == expected


def test_indic_script_survives_normalization():
    """Regression. `[^\\w\\s-]` matches Indic letters but not their combining
    vowel marks, so a naive punctuation strip turned "पनीर" into something no
    alias could match — and the import-time assert is what caught it."""
    assert normalize_surface("पनीर") == "पनीर"
    assert normalize_surface("బిర్యానీ") == "బిర్యానీ"


def test_the_spice_vocabulary_matches_the_menu_column():
    """`menu_items.spice` values must map with no translation layer."""
    for level in ("mild", "medium", "hot"):
        key = resolve(level)
        assert key is not None
        assert VOCABULARY[key].node_type is NodeType.spice_level


# ----------------------------------------------------------------- mapping
def test_an_ingredient_list_derives_the_allergen_profile():
    """The reason allergen suppression works on real data.

    No restaurant fills in an allergen field. They do list ingredients, and the
    concept edges turn cream into dairy and cashew into tree nuts.
    """
    edges = taste_edges_for(
        name="Paneer Butter Masala",
        ingredients=["paneer", "tomato", "cashew", "butter", "cream"],
        tags=["creamy", "mild", "rich"],
        veg=True, spice="mild",
    )
    assert "dairy" in edges
    assert "tree-nut" in edges
    assert edges["dairy"] > 0 and edges["tree-nut"] > 0


def test_bread_derives_gluten_from_flour():
    edges = taste_edges_for(
        name="Garlic Naan", ingredients=["refined flour", "garlic", "butter"],
        tags=["tandoor", "garlicky"], veg=True, spice="none",
    )
    assert "gluten" in edges
    assert "naan" in edges


def test_the_structured_veg_column_beats_a_word_in_the_text():
    """"served without chicken" must not make a veg dish non-veg."""
    edges = taste_edges_for(
        name="Veg Kolhapuri", description="a fiery curry, no chicken at all",
        veg=True, spice="hot",
    )
    assert "veg" in edges
    assert "non-veg" not in edges


def test_an_unrecognised_tag_produces_no_edge_rather_than_a_wrong_one():
    edges = taste_edges_for(
        name="Mystery Special", tags=["quantum", "artisanal-vibes"], veg=True,
    )
    assert not ({"quantum", "artisanal-vibes"} & edges.keys())
    assert edges.keys() <= set(VOCABULARY)


def test_every_produced_key_is_in_the_vocabulary():
    """The closure property, over a realistic spread of menu entries."""
    for kwargs in (
        {"name": "Chicken Biryani", "ingredients": ["basmati rice", "chicken"],
         "tags": ["aromatic", "dum cooked"], "veg": False, "spice": "medium"},
        {"name": "Gulab Jamun", "ingredients": ["milk solids", "sugar syrup"],
         "tags": ["sweet", "warm", "classic"], "veg": True, "spice": "none"},
        {"name": "Chilli Mushroom", "ingredients": ["mushroom", "soy sauce"],
         "tags": ["spicy", "tangy", "indo-chinese"], "veg": True, "spice": "hot"},
    ):
        assert taste_edges_for(**kwargs).keys() <= set(VOCABULARY)


def test_price_bands_are_relative_to_this_menu():
    """"Premium" at a dhaba is not "premium" at a fine-dining place, and a
    diner's price sensitivity is about where in a menu they shop."""
    low, high = price_bands([10000, 20000, 30000, 40000, 50000, 60000])
    cheap = taste_edges_for(name="X", price_paise=10000, bands=(low, high))
    dear = taste_edges_for(name="X", price_paise=60000, bands=(low, high))
    assert "budget" in cheap
    assert "premium" in dear


def test_too_few_dishes_produces_no_price_band():
    """A two-item menu has no meaningful tertiles, and inventing one would put
    a false 'premium' on half of it."""
    low, high = price_bands([10000, 60000])
    edges = taste_edges_for(name="X", price_paise=60000, bands=(low, high))
    assert not ({"budget", "premium"} & edges.keys())


def test_repetition_in_a_menu_entry_is_wording_not_intensity():
    """"paneer" in the name, the tags and the ingredients is one dish's worth of
    paneer, not three."""
    once = taste_edges_for(name="Paneer Tikka", veg=True)
    thrice = taste_edges_for(
        name="Paneer Tikka", ingredients=["paneer"], description="paneer paneer",
        veg=True,
    )
    assert thrice["paneer"] == max(once["paneer"], thrice["paneer"]) <= 1.0


def test_no_allergen_key_is_offered_to_the_extractor():
    """The extractor must not be able to form a medical belief."""
    from app.taste.extract import _vocabulary_prompt

    prompt = _vocabulary_prompt()
    for key in ALLERGEN_KEYS:
        assert key not in prompt.split(), f"{key} was offered to the model"
