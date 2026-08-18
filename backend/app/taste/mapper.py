"""Menu item -> taste nodes. The transfer mechanism, run per restaurant.

A preference learned at one restaurant is useless unless another restaurant's
menu can be scored against it. This is what makes that possible: each restaurant
independently expresses ITS OWN dishes in the shared vocabulary, so scoring a
diner against this menu reads only this tenant's rows. Nothing here ever looks
at another restaurant.

Nothing is invented. Every edge comes from a column the restaurant already
fills in — `veg`, `spice`, `tags`, `ingredients`, the dish name, the category
title, the price — passed through `vocabulary.resolve()`, which returns None for
anything outside the closed vocabulary. A menu item with unrecognised tags
simply gets fewer edges; it never gets a made-up one.

`taste_edges_for()` is deliberately a pure function of an item's fields, so the
mapping rules can be tested exhaustively with no database at all.
"""

from __future__ import annotations

import logging
import re

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.menu import MenuCategory, MenuItem
from app.models.taste import MenuItemTasteEdge
from app.taste.vocabulary import IMPLICATIONS, VOCABULARY, resolve

log = logging.getLogger("nokvo.taste.mapper")

# How much each source is worth as evidence about a dish. A restaurant's own
# tags are the most deliberate signal it gives us; a word in a description is
# the least.
W_DIET = 1.0
W_SPICE = 1.0
W_TAG = 1.0
W_NAME = 0.9
W_INGREDIENT = 0.8
W_CATEGORY = 0.7
W_PRICE = 0.5
W_DESCRIPTION = 0.4

# Damping when following a concept edge one hop. "implies" is a fact about the
# dish — cream really does mean dairy — so it barely damps. "related_to" is an
# association, and propagating it at full strength would make every biryani
# equally a bid for "aromatic".
DAMP_IMPLIES = 0.95
DAMP_RELATED = 0.5

# One hop only. Two hops turn "garlic naan" into a claim about Punjabi cuisine
# via a chain nobody inspected, and the graph's value depends on its edges being
# defensible one at a time.
_MAX_HOPS = 1

_TOKEN = re.compile(r"[\wऀ-ॿఀ-౿]+", re.UNICODE)


def _phrases(text: str) -> list[str]:
    """Unigrams and bigrams, so "green chilli" and "high protein" both resolve."""
    words = _TOKEN.findall((text or "").lower())
    out = list(words)
    out.extend(f"{a} {b}" for a, b in zip(words, words[1:]))
    return out


def _add(edges: dict[str, float], key: str | None, weight: float) -> None:
    """Keep the strongest evidence for a node rather than summing it.

    Summing would let a dish that says "paneer" in its name, its tags and its
    ingredients outrank a dish that is actually more paneer-forward but says so
    once. Repetition in a menu entry is wording, not intensity.
    """
    if key is None or weight <= 0:
        return
    if weight > edges.get(key, 0.0):
        edges[key] = weight


def price_bands(prices: list[int]) -> tuple[int, int]:
    """Tertile cut points for one restaurant's own price distribution.

    Deliberately relative to this menu, not to an absolute rupee figure:
    "premium" at a dhaba and "premium" at a fine-dining place are different
    numbers, and a diner's price sensitivity is about where in a menu they shop.
    """
    ordered = sorted(prices)
    if len(ordered) < 3:
        return (0, 2**62)  # too few dishes for the split to mean anything
    third = len(ordered) // 3
    return ordered[third], ordered[2 * third]


def taste_edges_for(
    *,
    name: str,
    description: str | None = None,
    veg: bool = True,
    spice: str | None = None,
    tags: list[str] | None = None,
    ingredients: list[str] | None = None,
    category_title: str | None = None,
    price_paise: int | None = None,
    bands: tuple[int, int] | None = None,
) -> dict[str, float]:
    """Every taste node this dish expresses, with a weight. Pure function."""
    edges: dict[str, float] = {}

    # Structured columns first — these are the ones the restaurant filled in
    # deliberately, and they are unambiguous.
    _add(edges, "veg" if veg else "non-veg", W_DIET)
    if spice and spice.lower() != "none":
        _add(edges, resolve(spice), W_SPICE)

    for tag in tags or []:
        _add(edges, resolve(tag), W_TAG)
    for ingredient in ingredients or []:
        _add(edges, resolve(ingredient), W_INGREDIENT)

    # Free text. The dish name is a strong signal ("Chicken Biryani" is about
    # chicken and biryani); the description is a weak one.
    for phrase in _phrases(name):
        _add(edges, resolve(phrase), W_NAME)
    for phrase in _phrases(description or ""):
        _add(edges, resolve(phrase), W_DESCRIPTION)
    if category_title:
        for phrase in _phrases(category_title):
            _add(edges, resolve(phrase), W_CATEGORY)

    if price_paise is not None and bands is not None:
        low, high = bands
        band = "budget" if price_paise <= low else (
            "premium" if price_paise > high else "mid-range"
        )
        _add(edges, band, W_PRICE)

    # One hop along the concept edges. This is where an ingredient list becomes
    # an allergen profile — "cream" implies "dairy" — without any restaurant
    # ever filling in an allergen field, which is the only reason allergen
    # suppression is possible on real data.
    for _ in range(_MAX_HOPS):
        derived: dict[str, float] = {}
        for source, target, relation, weight in IMPLICATIONS:
            if source not in edges:
                continue
            damp = DAMP_IMPLIES if relation == "implies" else DAMP_RELATED
            _add(derived, target, edges[source] * weight * damp)
        for key, weight in derived.items():
            _add(edges, key, weight)

    # A dish cannot be both. The structured `veg` column is authoritative, so a
    # "chicken" token in a description of a veg dish ("no chicken") loses.
    if veg:
        edges.pop("non-veg", None)
    else:
        edges.pop("veg", None)

    return {k: round(v, 4) for k, v in edges.items() if k in VOCABULARY}


class MenuTasteMapper:
    """Writes `menu_item_taste_edges` for one restaurant's menu."""

    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def map_restaurant(self, restaurant_id: int) -> int:
        """(Re)build every edge for this restaurant. Returns the edge count.

        Idempotent by delete-then-insert per restaurant: a menu item losing a
        tag must lose the edge, and an upsert alone would leave the stale one
        behind. Scoped to this restaurant, so rebuilding one tenant's mapping
        cannot touch another's.
        """
        rows = (
            await self._db.execute(
                select(MenuItem, MenuCategory.title)
                .join(MenuCategory, MenuItem.category_id == MenuCategory.id)
                .where(MenuItem.restaurant_id == restaurant_id)
            )
        ).all()
        if not rows:
            return 0

        bands = price_bands([item.price_paise for item, _ in rows])

        await self._db.execute(
            delete(MenuItemTasteEdge).where(
                MenuItemTasteEdge.restaurant_id == restaurant_id
            )
        )

        written = 0
        for item, category_title in rows:
            edges = taste_edges_for(
                name=item.name,
                description=item.description,
                veg=item.veg,
                spice=item.spice,
                tags=list(item.tags or []),
                ingredients=list(item.ingredients or []),
                category_title=category_title,
                price_paise=item.price_paise,
                bands=bands,
            )
            for key, weight in edges.items():
                self._db.add(
                    MenuItemTasteEdge(
                        menu_item_id=item.id,
                        restaurant_id=restaurant_id,
                        node_key=key,
                        weight=weight,
                    )
                )
                written += 1

        await self._db.commit()
        log.info(
            "mapped %d menu items to %d taste edges for restaurant %s",
            len(rows), written, restaurant_id,
        )
        return written
