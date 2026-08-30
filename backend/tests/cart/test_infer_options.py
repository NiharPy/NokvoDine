"""Reading options out of a diner's own words — and never out of a price list.

THE RULE THIS FILE GUARDS. Inference produces **option ids to pre-tick**. It
never adds, never prices, and its output is always shown to the diner before it
counts. A wrong guess costs a tap; `price_options` reads the money from the
database after they confirm. That boundary is the only reason a language step is
allowed anywhere near this path (README §5).

⚠️ NEGATION IS THE EXPENSIVE DIRECTION. "no onions" names onions, and a naive
match pre-ticks an *Onions* option in an "Extra fillings" group — charging for
the thing the diner asked to leave out. `app/discovery/query.py` records the
same trap for spice: getting it backwards "serves a chilli dish to someone who
asked to avoid one". Half of what follows is that one case.
"""

from __future__ import annotations

import pytest
from sqlalchemy import select

from app.cart.commands import CartOperation
from app.cart.extract import propose
from app.cart.infer import infer_options, positive_segments, split_modifiers
from app.cart.pipeline import Effect
from app.chat import customize as customizemod
from app.models.cart import CartItem
from app.models.menu_option import MenuOption, MenuOptionGroup

DINER = "919876543210"


async def _fillings(db, restaurant, item):
    """A multi-select group with the names a diner might type."""
    group = MenuOptionGroup(
        restaurant_id=restaurant.id, menu_item_id=item.id,
        title="Extra fillings", min_select=0, max_select=3,
    )
    db.add(group)
    await db.commit()
    await db.refresh(group)
    for order, (name, delta) in enumerate(
        (("Cheese", 4000), ("Guacamole", 6000), ("Onions", 0), ("Cheddar cheese", 5000))
    ):
        db.add(
            MenuOption(
                restaurant_id=restaurant.id, group_id=group.id, name=name,
                price_delta_paise=delta, sort_order=order,
            )
        )
    await db.commit()
    from app.cart.options import groups_for

    return next(g for g in await groups_for(db, item.id) if g.id == group.id)


# --------------------------------------------------------------- splitting


@pytest.mark.parametrize(
    "text,head,tail",
    [
        ("peri peri burrito with extra cheese", "peri peri burrito", "with extra cheese"),
        ("burrito no onions", "burrito", "no onions"),
        ("butter naan without butter", "butter naan", "without butter"),
        ("chicken biryani", "chicken biryani", ""),
        ("", "", ""),
    ],
)
def test_the_dish_is_separated_from_what_was_asked_about_it(text, head, tail):
    """THE RESOLVER CANNOT SEE PAST THE TAIL.

    It requires every reference token to appear in the item's name, so
    "burrito with extra cheese" matched nothing at all — the dish was
    unresolvable rather than merely uncustomized.
    """
    assert split_modifiers(text) == (head, tail)


def test_the_extractor_carries_the_tail_without_resolving_it():
    proposal = propose(
        "add peri peri burrito with extra cheese", CartOperation.add
    )

    assert proposal.item_reference == "peri peri burrito"
    assert proposal.modifier_text == "with extra cheese"
    # Still words. A proposal never carries an id and never carries a price.
    assert proposal.customizations == {}


# ---------------------------------------------------------------- negation


@pytest.mark.parametrize(
    "modifiers,expected",
    [
        ("with extra cheese", ["cheese"]),
        ("no onions", []),
        ("without onions", []),
        ("hold the onions", []),
        # The one that matters: a mixed request keeps the positive half only.
        ("extra cheese, no onions", ["cheese"]),
        ("cheese and guacamole", ["cheese", "guacamole"]),
    ],
)
def test_a_negated_segment_is_dropped_not_inverted(modifiers, expected):
    assert [s.casefold() for s in positive_segments(modifiers)] == expected


async def test_no_onions_never_pre_ticks_onions(db, restaurant, menu):
    """THE EXPENSIVE MISTAKE, ASSERTED DIRECTLY.

    "Onions" is a real option on this dish. A diner asking for none of them must
    not open a form with them ticked — that is a charge for the opposite of what
    they said.
    """
    group = await _fillings(db, restaurant, menu["chicken_biryani"])

    assert infer_options([group], "no onions") == {}
    assert infer_options([group], "extra cheese, no onions") != {}
    picked = infer_options([group], "extra cheese, no onions")[str(group.id)]
    assert str(group.options[2].id) not in picked  # Onions
    assert str(group.options[0].id) in picked      # Cheese


# --------------------------------------------------------------- matching


async def test_an_option_matches_when_its_own_name_is_named(db, restaurant, menu):
    group = await _fillings(db, restaurant, menu["chicken_biryani"])

    chosen = infer_options([group], "with cheese and guacamole")

    ids = chosen[str(group.id)].split("+")
    assert str(group.options[0].id) in ids
    assert str(group.options[1].id) in ids


async def test_a_narrower_word_does_not_select_a_wider_option(
    db, restaurant, menu
):
    """"cheese" must not select "Cheddar cheese".

    The subset test runs one way on purpose: every word of the OPTION must
    appear in what the diner said. The other direction charges for something
    more specific than they named.
    """
    group = await _fillings(db, restaurant, menu["chicken_biryani"])

    ids = infer_options([group], "with cheese")[str(group.id)].split("+")

    assert str(group.options[0].id) in ids       # Cheese
    assert str(group.options[3].id) not in ids   # Cheddar cheese


async def test_a_sold_out_option_is_never_inferred(db, restaurant, menu):
    """Pre-ticking one would produce a form whose own submission is refused."""
    group = await _fillings(db, restaurant, menu["chicken_biryani"])
    group.options[0].available = False
    await db.commit()
    from app.cart.options import groups_for

    reloaded = await groups_for(db, menu["chicken_biryani"].id)

    assert infer_options(reloaded, "with cheese") == {}


async def test_an_inference_cannot_exceed_the_groups_own_limit(
    db, restaurant, menu
):
    """An over-eager guess must not build a selection `price_options` refuses —
    the diner would see the refusal with no idea what caused it."""
    group = await _fillings(db, restaurant, menu["chicken_biryani"])
    group.max_select = 1
    await db.commit()
    from app.cart.options import groups_for

    reloaded = await groups_for(db, menu["chicken_biryani"].id)

    chosen = infer_options(reloaded, "cheese and guacamole and onions")

    assert len(chosen[str(group.id)].split("+")) == 1


def test_nothing_is_inferred_from_nothing():
    assert infer_options([], "") == {}
    assert infer_options([], "with everything") == {}


# ------------------------------------------------------ pre-ticking the flow


async def test_the_guess_arrives_pre_ticked_and_editable(db, restaurant, menu):
    """"Infer, but confirm before pricing" — the whole rule, in one assertion.

    The form opens with cheese ticked. Nothing has been added and nothing has
    been priced; the diner can untick it and the submission is what counts.
    """
    item = menu["chicken_biryani"]
    group = await _fillings(db, restaurant, item)
    inferred = infer_options([group], "with extra cheese")

    built = customizemod.screen_data(item, [group], inferred)

    assert built["data"]["g1_init_multi"] == [str(group.options[0].id)]
    assert (await db.execute(select(CartItem))).scalars().all() == []


async def test_what_the_diner_said_beats_the_restaurants_default(
    db, restaurant, menu
):
    """A default is a guess about everyone; their words are about this order."""
    item = menu["chicken_biryani"]
    group = await _fillings(db, restaurant, item)
    group.options[1].is_default = True  # Guacamole
    await db.commit()
    from app.cart.options import groups_for

    reloaded = await groups_for(db, item.id)
    inferred = infer_options(reloaded, "with cheese")

    built = customizemod.screen_data(item, reloaded, inferred)

    assert built["data"]["g1_init_multi"] == [str(group.options[0].id)]


# --------------------------------------------------------- the typed path


async def test_a_typed_order_for_a_customizable_dish_adds_nothing(
    db, restaurant, menu
):
    """The rule the tap path has always followed, now on the typed path too.

    Before this, a typed "add a burrito" walked straight past the dish's
    questions — and once a group was required, `price_options` refused it, so
    the diner got an error instead of the choice they were entitled to.
    """
    from app.cart.pipeline import CartPipeline
    from app.router.schemas import Complexity, RoutingDecision

    item = menu["chicken_biryani"]
    group = await _fillings(db, restaurant, item)

    outcome = await CartPipeline(db).handle(
        RoutingDecision(
            intent="simple_cart_add",
            model="mistral-small",
            confidence=0.95,
            complexity=Complexity.simple,
            intents=["simple_cart_add"],
            language="en",
            source="llm",
        ),
        "add chicken biryani with extra cheese",
        restaurant.id,
        DINER,
    )

    assert outcome.effect is Effect.needs_options
    assert outcome.needs_options_item_id == item.id
    assert outcome.inferred == {str(group.id): str(group.options[0].id)}
    assert (await db.execute(select(CartItem))).scalars().all() == []
