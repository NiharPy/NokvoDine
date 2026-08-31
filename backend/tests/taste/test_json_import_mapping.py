"""A pasted dish has to reach the knowledge graph.

⚠️ THE GAP THIS COVERS IS WIDER THAN THE JSON IMPORTER. `MenuTasteMapper` is
only ever called from `python -m app.taste.build`, so a menu edited through any
console path leaves `menu_item_taste_edges` stale until somebody runs a CLI.
A dish that is not in that table is invisible to every surface built on §26 —
recommendations, the gap analysis, the heat grid — while looking perfectly fine
on the menu page. The JSON importer re-maps on the way out so a pasted menu is
at least never born invisible, and these tests hold that in place.

Lives here rather than beside the API tests because it needs the seeded
vocabulary; `tests/api/` has no `taste_nodes` rows, which is the case
`test_an_unseeded_vocabulary_is_skipped_not_failed` covers.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.menu import json_import
from app.models import MenuItemTasteEdge, TasteNode
from app.schemas.menu_json import MenuJSONIn

pytestmark = pytest.mark.asyncio


# A dish `_MENU_A` does not have — that fixture already sells a Paneer Butter
# Masala, and pasting a name it holds would exercise the skip path instead.
PANEER = {
    "category": "Main Course",
    "name": "Paneer Tikka Masala",
    "price": 340,
    "veg": True,
    "spice": "mild",
    "tags": ["creamy", "rich"],
    "ingredients": ["paneer", "tomato", "cream", "butter"],
}


def _items(*entries: dict) -> list:
    return MenuJSONIn.model_validate({"items": list(entries)}).items


async def _edges(db, restaurant_id: int) -> dict[int, set[str]]:
    rows = (
        await db.execute(
            select(MenuItemTasteEdge.menu_item_id, MenuItemTasteEdge.node_key).where(
                MenuItemTasteEdge.restaurant_id == restaurant_id
            )
        )
    ).all()
    out: dict[int, set[str]] = {}
    for item_id, key in rows:
        out.setdefault(item_id, set()).add(key)
    return out


async def test_a_pasted_dish_is_on_the_graph_immediately(db, restaurant_a):
    """The point of re-mapping inside the import."""
    before = await _edges(db, restaurant_a.id)

    result = await json_import.import_items(db, restaurant_a.id, _items(PANEER))

    assert result.added == 1
    assert result.taste_mapped is True

    after = await _edges(db, restaurant_a.id)
    assert len(after) == len(before) + 1

    new_item = set(after) - set(before)
    concepts = after[new_item.pop()]
    # Straight off the fields the paste carried — which is why the importer
    # writes `tags` and `ingredients` rather than only name and price.
    assert "paneer" in concepts
    assert "veg" in concepts


async def test_the_dishes_that_were_already_mapped_stay_mapped(db, restaurant_a):
    """⚠️ `map_restaurant` IS DELETE-THEN-INSERT OVER THE WHOLE RESTAURANT, so
    the import is rebuilding every existing dish's edges too, not only the new
    one's. That is fine — it is idempotent — but it means a bug in the re-map
    would silently empty the graph for a restaurant whose menu was fine."""
    before = await _edges(db, restaurant_a.id)
    assert before, "fixture must have mapped the menu"

    await json_import.import_items(db, restaurant_a.id, _items(PANEER))

    after = await _edges(db, restaurant_a.id)
    for item_id, concepts in before.items():
        assert after[item_id] == concepts


async def test_a_paste_that_adds_nothing_does_not_touch_the_graph(db, restaurant_a):
    """A re-paste of a menu already imported is a no-op, and rebuilding every
    edge for it would be work with no result."""
    duplicate = {**PANEER, "name": "Paneer Butter Masala"}  # `_MENU_A` sells it

    result = await json_import.import_items(db, restaurant_a.id, _items(duplicate))

    assert result.added == 0
    assert result.taste_mapped is False, "nothing changed, so nothing to re-map"


async def test_the_re_map_stays_inside_one_restaurant(db, restaurant_a, restaurant_b):
    """⚠️ THE ONE THAT MUST NOT REGRESS. `map_restaurant` deletes before it
    inserts; a missing `restaurant_id` filter in that delete would wipe the
    other tenant's graph on somebody else's import. §26 calls a cross-tenant
    fault the failure that ends the Tech Provider relationship.

    Written with two restaurants on purpose — `tests/taste/test_no_cross_tenant_leak.py`
    warns that a single-tenant fixture makes assertions like this vacuous.
    """
    untouched = await _edges(db, restaurant_b.id)
    assert untouched

    await json_import.import_items(db, restaurant_a.id, _items(PANEER))

    assert await _edges(db, restaurant_b.id) == untouched


async def test_an_unseeded_vocabulary_is_skipped_not_failed(db, restaurant_a):
    """⚠️ A DEPLOYMENT THAT NEVER RAN `app.taste.build` STILL IMPORTS MENUS.

    Every edge would fail its foreign key onto `taste_nodes`, and an import that
    threw — or logged a stack trace — because of a feature the restaurant is not
    using would be the wrong trade. The dishes are what the operator asked for;
    the graph is a consequence.
    """
    await db.execute(TasteNode.__table__.delete())
    await db.commit()

    result = await json_import.import_items(db, restaurant_a.id, _items(PANEER))

    assert result.added == 1
    assert result.taste_mapped is False

    # And the session is still usable by whatever the caller does next — the
    # staff route writes an audit row after this.
    assert await db.scalar(select(TasteNode.key).limit(1)) is None
