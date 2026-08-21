"""The prose above the list has to describe the list.

Found live. Asked "what are your top 5 best?", the agent replied:

    "Top picks from our menu: Paneer Butter Masala ₹340, Butter Chicken ₹420,
     Chicken Biryani ₹380, Chicken 65 ₹320, and Paneer Tikka ₹280."

…above a tappable list of the three dishes that had actually been ordered. Both
were on the diner's screen at once. The model was reading the `[popular]` tags
in the menu facts — the kitchen's own label — and calling them top picks.

These tests are about what the model is shown, not what it writes. A model can
always phrase something badly; it cannot cite evidence it was never given.
"""

from __future__ import annotations

import pytest

from app.chat.composer import (
    NO_POPULARITY_RULES,
    POPULARITY_RULES,
    ReplyComposer,
)
from app.models.order import OrderStatus

from .test_popular import place


async def facts(db, restaurant):
    return await ReplyComposer(db)._facts(restaurant.id, "919000000009")


@pytest.mark.asyncio
async def test_the_ranking_reaches_the_model(db, restaurant, menu):
    await place(db, restaurant, [(menu["chicken_biryani"], 9)])
    await place(db, restaurant, [(menu["paneer_tikka"], 2)])

    block = await facts(db, restaurant)

    assert "MOST ORDERED" in block
    assert "1. Chicken Biryani" in block
    assert "2. Paneer Tikka" in block


@pytest.mark.asyncio
async def test_the_model_is_never_given_a_number_to_quote(db, restaurant, menu):
    """A model handed "ordered 247 times" will eventually say it.

    How much a restaurant sells is its own business, and the facts block is the
    only place that number could come from — so it is never in it.
    """
    await place(db, restaurant, [(menu["coke"], 247)])

    block = await facts(db, restaurant)
    ordered = block.split("MOST ORDERED", 1)[1].splitlines()[1]

    assert "247" not in ordered
    assert ordered.strip() == "1. Coke"


@pytest.mark.asyncio
async def test_no_order_history_means_no_block_at_all(db, restaurant, menu):
    """Not an empty heading. A heading with nothing under it is an invitation
    to fill it in, and the menu's `popular` tags are sitting right above."""
    assert "MOST ORDERED" not in await facts(db, restaurant)


@pytest.mark.asyncio
async def test_a_cancelled_order_does_not_reach_the_model(db, restaurant, menu):
    await place(
        db, restaurant, [(menu["mutton_biryani"], 30)], status=OrderStatus.cancelled
    )
    assert "MOST ORDERED" not in await facts(db, restaurant)


@pytest.mark.asyncio
async def test_the_window_is_stated_so_the_model_can_be_accurate(
    db, restaurant, menu
):
    """"This month" and "ever" are different claims, and the model is told which."""
    await place(db, restaurant, [(menu["coke"], 1)], days_ago=200)
    assert "all time" in await facts(db, restaurant)

    for _ in range(6):
        await place(db, restaurant, [(menu["butter_naan"], 1)])
    assert "last 30 days" in await facts(db, restaurant)


# ------------------------------------------------------------------- rules


@pytest.mark.asyncio
async def test_the_rules_that_ride_along_match_the_evidence(
    db, restaurant, menu, monkeypatch
):
    """Conditional, like `PROFILE_RULES`, and for the same reason.

    A restaurant with no ranking must get exactly the instruction that fits its
    facts — being told to answer from a block it does not have is how a model
    ends up inventing one.
    """
    seen: list[str] = []

    class Recorder:
        async def complete(self, decision, messages):
            seen.append(messages[0]["content"])
            return "ok", []

    composer = ReplyComposer(db)
    composer._dispatcher = Recorder()

    from app.router.schemas import RoutingDecision
    from app.router.taxonomy import Complexity, Intent

    decision = RoutingDecision(
        intent=Intent.general_food_recommendation,
        model="nano",
        confidence=0.9,
        complexity=Complexity.normal,
        language="en",
        source="llm",
    )

    await composer.compose(decision, "whats best here", restaurant.id, "919000000009")
    assert NO_POPULARITY_RULES in seen[-1]
    assert POPULARITY_RULES not in seen[-1]

    await place(db, restaurant, [(menu["coke"], 3)])
    await composer.compose(decision, "whats best here", restaurant.id, "919000000009")
    assert POPULARITY_RULES in seen[-1]


def test_the_rules_forbid_the_kitchens_own_label_as_evidence():
    """The exact confusion that produced the wrong answer live."""
    assert "popular" in POPULARITY_RULES
    assert "KITCHEN'S OWN LABEL" in POPULARITY_RULES
    assert "Never quote how many times" in POPULARITY_RULES
