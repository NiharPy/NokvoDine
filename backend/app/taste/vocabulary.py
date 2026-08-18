"""The controlled vocabulary — every concept the graph is allowed to hold.

THE POINT OF A CLOSED VOCABULARY

`app/cart/commands.py` makes an invented price or menu id *unrepresentable*
rather than merely forbidden. This is the same move for the graph: an extractor
reading a diner's message can only ever propose a key from this file, and
`resolve()` returns None for everything else, so a hallucinated concept cannot
become a node. Nodes are seeded from here and never created at write time.

That closedness is also what makes the graph transferable at all. If restaurant
A could mint "creamy-ish" and restaurant B "extra creamy", the two would never
meet. One vocabulary means a preference formed anywhere lands anywhere.

WHERE THE VOCABULARY CAME FROM

Mostly not invented: `app/seed.py` already writes `tags` and `ingredients` on
every menu item, and `menu_items.veg` / `.spice` are already structured. Those
supply the attribute, ingredient, diet and spice families almost entirely. The
cuisine and dish_concept families are extended by hand, because a diner asks for
"biryani" far more often than any single restaurant's tag set contains.

Growing this file is expected and cheap. Removing a key is not: edges reference
it, so deletions need a migration.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass

from app.models.taste import NodeType


@dataclass(frozen=True, slots=True)
class VocabNode:
    key: str
    node_type: NodeType
    # How this reads to a diner. The key is stable; this is tunable wording.
    label: str


def _n(key: str, node_type: NodeType, label: str | None = None) -> VocabNode:
    return VocabNode(key, node_type, label or key.replace("-", " "))


# --------------------------------------------------------------------- diet
#
# The highest-stakes family. A wrong `veg` reaches a diner as a dish they will
# not eat, and for `jain` and `halal` it is a religious observance rather than a
# preference — which is why `app/taste/graph.py` suppresses a contradicted diet
# node entirely instead of picking the heavier side.
_DIET = [
    _n("veg", NodeType.diet, "vegetarian"),
    _n("non-veg", NodeType.diet, "eats meat"),
    _n("vegan", NodeType.diet, "vegan"),
    _n("jain", NodeType.diet, "Jain"),
    _n("halal", NodeType.diet, "halal"),
    _n("eggetarian", NodeType.diet, "eats egg, no meat"),
]

# -------------------------------------------------------------- spice level
# Deliberately the same three values as `menu_items.spice`, so a dish's own
# column maps across with no translation. ("none" is not a preference — nobody
# prefers the absence of spice as such — so it is not a node.)
_SPICE = [
    _n("mild", NodeType.spice_level, "mild"),
    _n("medium", NodeType.spice_level, "medium spice"),
    _n("hot", NodeType.spice_level, "spicy"),
]

# ------------------------------------------------------------------ cuisine
_CUISINE = [
    _n("north-indian", NodeType.cuisine, "North Indian"),
    _n("south-indian", NodeType.cuisine, "South Indian"),
    _n("hyderabadi", NodeType.cuisine, "Hyderabadi"),
    _n("andhra", NodeType.cuisine, "Andhra"),
    _n("telangana", NodeType.cuisine, "Telangana"),
    _n("punjabi", NodeType.cuisine, "Punjabi"),
    _n("mughlai", NodeType.cuisine, "Mughlai"),
    _n("maharashtrian", NodeType.cuisine, "Maharashtrian"),
    _n("bengali", NodeType.cuisine, "Bengali"),
    _n("gujarati", NodeType.cuisine, "Gujarati"),
    _n("kerala", NodeType.cuisine, "Kerala"),
    _n("chettinad", NodeType.cuisine, "Chettinad"),
    _n("rajasthani", NodeType.cuisine, "Rajasthani"),
    _n("indo-chinese", NodeType.cuisine, "Indo-Chinese"),
    _n("continental", NodeType.cuisine, "Continental"),
    _n("italian", NodeType.cuisine, "Italian"),
]

# ------------------------------------------------------------- dish concept
# The unit a diner actually names. "biryani" has to be one node across every
# restaurant that spells it differently — this family is the main reason the
# graph transfers at all.
_DISH = [
    _n("biryani", NodeType.dish_concept, "biryani"),
    _n("pulao", NodeType.dish_concept, "pulao"),
    _n("curry", NodeType.dish_concept, "curry"),
    _n("korma", NodeType.dish_concept, "korma"),
    _n("tikka", NodeType.dish_concept, "tikka"),
    _n("kebab", NodeType.dish_concept, "kebab"),
    _n("tandoori", NodeType.dish_concept, "tandoori"),
    _n("naan", NodeType.dish_concept, "naan"),
    _n("roti", NodeType.dish_concept, "roti"),
    _n("paratha", NodeType.dish_concept, "paratha"),
    _n("dosa", NodeType.dish_concept, "dosa"),
    _n("idli", NodeType.dish_concept, "idli"),
    _n("vada", NodeType.dish_concept, "vada"),
    _n("thali", NodeType.dish_concept, "thali"),
    _n("dal", NodeType.dish_concept, "dal"),
    _n("rice", NodeType.dish_concept, "rice"),
    _n("noodles", NodeType.dish_concept, "noodles"),
    _n("soup", NodeType.dish_concept, "soup"),
    _n("salad", NodeType.dish_concept, "salad"),
    _n("wrap", NodeType.dish_concept, "wrap"),
    _n("dessert", NodeType.dish_concept, "dessert"),
    _n("starter", NodeType.dish_concept, "starter"),
]

# --------------------------------------------------------------- ingredient
_INGREDIENT = [
    _n("paneer", NodeType.ingredient, "paneer"),
    _n("chicken", NodeType.ingredient, "chicken"),
    _n("mutton", NodeType.ingredient, "mutton"),
    _n("fish", NodeType.ingredient, "fish"),
    _n("prawn", NodeType.ingredient, "prawn"),
    _n("egg", NodeType.ingredient, "egg"),
    _n("mushroom", NodeType.ingredient, "mushroom"),
    _n("potato", NodeType.ingredient, "potato"),
    _n("cauliflower", NodeType.ingredient, "cauliflower"),
    _n("spinach", NodeType.ingredient, "spinach"),
    _n("lentils", NodeType.ingredient, "lentils"),
    _n("chickpea", NodeType.ingredient, "chickpea"),
    _n("cheese", NodeType.ingredient, "cheese"),
    _n("butter", NodeType.ingredient, "butter"),
    _n("cream", NodeType.ingredient, "cream"),
    _n("yoghurt", NodeType.ingredient, "yoghurt"),
    _n("cashew", NodeType.ingredient, "cashew"),
    _n("coconut", NodeType.ingredient, "coconut"),
    _n("tomato", NodeType.ingredient, "tomato"),
    _n("onion", NodeType.ingredient, "onion"),
    _n("garlic", NodeType.ingredient, "garlic"),
    _n("ginger", NodeType.ingredient, "ginger"),
    _n("green-chilli", NodeType.ingredient, "green chilli"),
    _n("bell-pepper", NodeType.ingredient, "bell pepper"),
    _n("saffron", NodeType.ingredient, "saffron"),
    _n("cardamom", NodeType.ingredient, "cardamom"),
    _n("wheat", NodeType.ingredient, "wheat"),
    _n("corn", NodeType.ingredient, "corn"),
]

# ---------------------------------------------------------------- attribute
# The texture-and-mood family, and the one a diner uses when they cannot name a
# dish: "something creamy", "not too heavy". Almost all of these are already
# written by `app/seed.py` as menu item tags.
_ATTRIBUTE = [
    _n("creamy", NodeType.attribute, "creamy"),
    _n("spicy", NodeType.attribute, "spicy"),
    _n("tangy", NodeType.attribute, "tangy"),
    _n("crispy", NodeType.attribute, "crispy"),
    _n("smoky", NodeType.attribute, "smoky"),
    _n("rich", NodeType.attribute, "rich"),
    _n("sweet", NodeType.attribute, "sweet"),
    _n("aromatic", NodeType.attribute, "aromatic"),
    _n("comfort", NodeType.attribute, "comfort food"),
    _n("grilled", NodeType.attribute, "grilled"),
    _n("tandoor", NodeType.attribute, "tandoor cooked"),
    _n("fried", NodeType.attribute, "fried"),
    _n("light", NodeType.attribute, "light"),
    _n("healthy", NodeType.attribute, "healthy"),
    _n("high-protein", NodeType.attribute, "high protein"),
    _n("slow-cooked", NodeType.attribute, "slow cooked"),
    _n("one-pot", NodeType.attribute, "one pot"),
    _n("wholegrain", NodeType.attribute, "wholegrain"),
    _n("garlicky", NodeType.attribute, "garlicky"),
    _n("fiery", NodeType.attribute, "fiery"),
    _n("chilled", NodeType.attribute, "chilled"),
    _n("soft", NodeType.attribute, "soft"),
    _n("street-food", NodeType.attribute, "street food"),
    _n("classic", NodeType.attribute, "classic"),
]

# ----------------------------------------------------------------- allergen
#
# READ THE RULE IN `app/taste/graph.py` BEFORE USING THESE.
#
# Allergen nodes may only ever SUPPRESS a candidate dish. They are never
# rendered, never asserted, and never the basis for telling a diner a dish is
# safe. A wrong "likes spicy" costs a bad suggestion; a wrong "no peanuts here"
# costs a hospital visit, and those two errors do not belong in one mechanism.
_ALLERGEN = [
    _n("peanut", NodeType.allergen, "peanut"),
    _n("tree-nut", NodeType.allergen, "tree nuts"),
    _n("dairy", NodeType.allergen, "dairy"),
    _n("gluten", NodeType.allergen, "gluten"),
    _n("egg-allergen", NodeType.allergen, "egg"),
    _n("soy", NodeType.allergen, "soy"),
    _n("shellfish", NodeType.allergen, "shellfish"),
    _n("sesame", NodeType.allergen, "sesame"),
    _n("mustard", NodeType.allergen, "mustard"),
]

# --------------------------------------------------------------- price band
_PRICE = [
    _n("budget", NodeType.price_band, "budget"),
    _n("mid-range", NodeType.price_band, "mid-range"),
    _n("premium", NodeType.price_band, "premium"),
]


VOCABULARY: dict[str, VocabNode] = {
    node.key: node
    for node in (
        *_DIET, *_SPICE, *_CUISINE, *_DISH,
        *_INGREDIENT, *_ATTRIBUTE, *_ALLERGEN, *_PRICE,
    )
}


# Surface form -> canonical key.
#
# Three jobs: the tag wording `app/seed.py` actually writes ("high protein",
# "slow cooked", "dum cooked"); spelling and transliteration variants a diner
# types ("biriyani", "panner", "पनीर"); and the ingredient synonyms restaurants
# use for the same thing ("curd", "dahi", "yoghurt").
#
# Deliberately NOT fuzzy. `ReferentResolver` needs fuzziness because it matches
# against 13 dish names where a near-miss is recoverable; here a near-miss
# writes a durable wrong belief about a person, so unknown input is dropped.
ALIASES: dict[str, str] = {
    # --- seed tag wording
    "high protein": "high-protein",
    "slow cooked": "slow-cooked",
    "dum cooked": "slow-cooked",
    "one pot": "one-pot",
    "indo chinese": "indo-chinese",
    "street food": "street-food",
    "warm": "comfort",
    # --- diet
    "vegetarian": "veg", "veggie": "veg", "pure veg": "veg", "shakahari": "veg",
    "no meat": "veg", "शाकाहारी": "veg", "శాకాహారం": "veg",
    "non vegetarian": "non-veg", "nonveg": "non-veg", "non veg": "non-veg",
    "meat": "non-veg", "mansahari": "non-veg",
    "eggitarian": "eggetarian",
    # --- spice
    "not spicy": "mild", "less spicy": "mild", "kam mirchi": "mild",
    "karam takkuva": "mild", "medium spicy": "medium",
    "very spicy": "hot", "extra spicy": "hot", "spicy food": "hot",
    "teekha": "hot", "karam": "hot",
    # --- dish concepts
    "biriyani": "biryani", "briyani": "biryani", "biryani rice": "biryani",
    "बिरयानी": "biryani", "బిర్యానీ": "biryani",
    "nan": "naan", "chapati": "roti", "chapathi": "roti", "phulka": "roti",
    "parantha": "paratha", "porotta": "paratha",
    "daal": "dal", "dhal": "dal", "lentil curry": "dal",
    "gravy": "curry", "sabzi": "curry", "curries": "curry",
    "sweets": "dessert", "mithai": "dessert", "sweet dish": "dessert",
    "appetizer": "starter", "appetiser": "starter", "starters": "starter",
    "grill": "tandoori", "tandoori dish": "tandoori",
    # --- ingredients
    "panner": "paneer", "panir": "paneer", "cottage cheese": "paneer",
    "पनीर": "paneer", "పనీర్": "paneer",
    "murgh": "chicken", "chiken": "chicken", "चिकन": "chicken",
    "కోడి": "chicken", "kodi": "chicken",
    "lamb": "mutton", "goat": "mutton", "gosht": "mutton",
    "shrimp": "prawn", "prawns": "prawn",
    "anda": "egg", "eggs": "egg",
    "mushrooms": "mushroom", "khumb": "mushroom",
    "aloo": "potato", "potatoes": "potato",
    "gobi": "cauliflower", "cauli": "cauliflower",
    "palak": "spinach",
    "black lentils": "lentils", "kidney beans": "lentils", "urad": "lentils",
    "toor": "lentils", "moong": "lentils", "rajma": "lentils",
    "chana": "chickpea", "chole": "chickpea", "chickpeas": "chickpea",
    "curd": "yoghurt", "dahi": "yoghurt", "yogurt": "yoghurt",
    "perugu": "yoghurt",
    "kaju": "cashew", "cashews": "cashew", "cashewnut": "cashew",
    "nariyal": "coconut", "kobbari": "coconut",
    "tomatoes": "tomato", "onions": "onion", "pyaz": "onion",
    "lehsun": "garlic", "adrak": "ginger",
    "green chilli": "green-chilli", "green chillies": "green-chilli",
    "hari mirch": "green-chilli", "chilli": "green-chilli",
    "bell pepper": "bell-pepper", "capsicum": "bell-pepper",
    "elaichi": "cardamom", "kesar": "saffron",
    "refined flour": "wheat", "maida": "wheat", "atta": "wheat",
    "whole wheat flour": "wheat", "wheat flour": "wheat",
    "milk solids": "dairy", "khoya": "dairy", "milk": "dairy",
    "sweet corn": "corn",
    # --- allergens (only ever suppress; see the family comment above)
    "peanuts": "peanut", "groundnut": "peanut", "moongphali": "peanut",
    "tree nuts": "tree-nut", "nuts": "tree-nut", "almond": "tree-nut",
    "pistachio": "tree-nut", "walnut": "tree-nut", "badam": "tree-nut",
    "lactose": "dairy", "milk allergy": "dairy",
    "wheat allergy": "gluten", "celiac": "gluten", "coeliac": "gluten",
    "egg allergy": "egg-allergen",
    "soya": "soy", "soy sauce": "soy", "tofu": "soy",
    "shell fish": "shellfish", "crab": "shellfish", "lobster": "shellfish",
    "til": "sesame", "gingelly": "sesame",
    "sarson": "mustard",
    # --- price
    "cheap": "budget", "affordable": "budget", "sasta": "budget",
    "mid range": "mid-range", "moderate": "mid-range",
    "expensive": "premium", "luxury": "premium", "fine dining": "premium",
}


# Concept implications: (source, target, relation, weight).
#
# Directed, because implication is not symmetric — paneer implies vegetarian,
# vegetarian does not imply paneer. This is the relational tissue that lets a
# preference expressed one way surface a dish described another way, and it is
# also how a dish's ingredient list becomes its allergen profile without any
# restaurant having to fill in an allergen field.
IMPLICATIONS: tuple[tuple[str, str, str, float], ...] = (
    # ingredient -> diet
    ("paneer", "veg", "implies", 1.0),
    ("lentils", "veg", "implies", 1.0),
    ("chickpea", "veg", "implies", 1.0),
    ("mushroom", "veg", "implies", 1.0),
    ("chicken", "non-veg", "implies", 1.0),
    ("mutton", "non-veg", "implies", 1.0),
    ("fish", "non-veg", "implies", 1.0),
    ("prawn", "non-veg", "implies", 1.0),
    # ingredient -> allergen. What makes suppression work with no allergen
    # column anywhere: restaurants already list ingredients.
    ("paneer", "dairy", "implies", 1.0),
    ("cheese", "dairy", "implies", 1.0),
    ("butter", "dairy", "implies", 1.0),
    ("cream", "dairy", "implies", 1.0),
    ("yoghurt", "dairy", "implies", 1.0),
    ("cashew", "tree-nut", "implies", 1.0),
    ("wheat", "gluten", "implies", 1.0),
    ("egg", "egg-allergen", "implies", 1.0),
    ("prawn", "shellfish", "implies", 1.0),
    # dish -> ingredient / attribute
    ("biryani", "rice", "related_to", 0.9),
    ("pulao", "rice", "related_to", 0.9),
    ("biryani", "aromatic", "related_to", 0.6),
    ("biryani", "one-pot", "related_to", 0.6),
    ("korma", "creamy", "related_to", 0.7),
    ("tikka", "grilled", "related_to", 0.8),
    ("tandoori", "tandoor", "related_to", 0.9),
    ("kebab", "grilled", "related_to", 0.8),
    ("naan", "wheat", "implies", 0.9),
    ("roti", "wheat", "implies", 0.9),
    ("paratha", "wheat", "implies", 0.9),
    ("dal", "lentils", "implies", 0.9),
    ("dosa", "south-indian", "related_to", 0.8),
    ("idli", "south-indian", "related_to", 0.8),
    ("vada", "south-indian", "related_to", 0.8),
    ("dessert", "sweet", "related_to", 0.9),
    # attribute <-> attribute
    ("fiery", "spicy", "implies", 0.9),
    ("spicy", "hot", "related_to", 0.8),
    ("rich", "creamy", "related_to", 0.6),
    ("comfort", "creamy", "related_to", 0.4),
    # cuisine <-> attribute
    ("hyderabadi", "biryani", "related_to", 0.7),
    ("hyderabadi", "spicy", "related_to", 0.5),
    ("andhra", "spicy", "related_to", 0.7),
    ("chettinad", "spicy", "related_to", 0.6),
    ("mughlai", "creamy", "related_to", 0.6),
    ("punjabi", "north-indian", "implies", 0.9),
    ("hyderabadi", "telangana", "related_to", 0.6),
)


# Keep the Devanagari and Telugu blocks explicitly. `\w` matches Indic
# *letters* but not their combining vowel marks (category Mc/Mn), so a bare
# `[^\w\s-]` strips the matra out of "पनीर" and the alias never matches. Same
# two ranges `app/router/normalize.py` and the composer's script check use.
_PUNCT = re.compile(r"[^\w\s\-\u0900-\u097F\u0C00-\u0C7F]", re.UNICODE)
_WS = re.compile(r"[\s_]+")


def normalize_surface(text: str) -> str:
    """Fold a surface form to the shape keys and aliases are written in.

    NFKC first so a composed and a decomposed "पनीर" are the same string —
    without it an alias table containing Indic script silently half-works.
    """
    folded = unicodedata.normalize("NFKC", (text or "")).lower().strip()
    folded = _PUNCT.sub(" ", folded)
    return _WS.sub(" ", folded).strip()


def resolve(surface: str) -> str | None:
    """The canonical node key for a surface form, or None if it is not in the
    vocabulary.

    None is the important return value. Every caller — the menu mapper, the
    conversational extractor — routes its input through here, so a concept that
    does not exist cannot be written. Compare `ReferentResolver`, which returns
    no match rather than the closest dish for the same reason.
    """
    folded = normalize_surface(surface)
    if not folded:
        return None
    if folded in VOCABULARY:
        return folded
    if folded in ALIASES:
        return ALIASES[folded]
    # Hyphen/space equivalence, so "high-protein" and "high protein" both land
    # without needing two alias entries for every multi-word key.
    dashed = folded.replace(" ", "-")
    if dashed in VOCABULARY:
        return dashed
    if dashed in ALIASES:
        return ALIASES[dashed]
    spaced = folded.replace("-", " ")
    return ALIASES.get(spaced)


def keys_of_type(node_type: NodeType) -> tuple[str, ...]:
    return tuple(k for k, v in VOCABULARY.items() if v.node_type is node_type)


ALLERGEN_KEYS: frozenset[str] = frozenset(keys_of_type(NodeType.allergen))
DIET_KEYS: frozenset[str] = frozenset(keys_of_type(NodeType.diet))


# ---------------------------------------------------------------- integrity
#
# Import-time, in the style of `taxonomy.py`'s completeness assert. A broken
# vocabulary is a data-integrity bug that would otherwise surface much later as
# a foreign key violation on an edge insert.
_bad_alias = {s: k for s, k in ALIASES.items() if k not in VOCABULARY}
assert not _bad_alias, f"aliases point at unknown keys: {_bad_alias}"

_shadowed = sorted(set(ALIASES) & set(VOCABULARY))
assert not _shadowed, (
    f"these are both a key and an alias, so resolve() would never reach the "
    f"alias: {_shadowed}"
)

_unnormalized = sorted(s for s in ALIASES if normalize_surface(s) != s)
assert not _unnormalized, (
    f"alias keys must already be normalized or lookup misses them: {_unnormalized}"
)

_bad_implication = [
    (a, b) for a, b, _r, _w in IMPLICATIONS if a not in VOCABULARY or b not in VOCABULARY
]
assert not _bad_implication, f"implications reference unknown keys: {_bad_implication}"
