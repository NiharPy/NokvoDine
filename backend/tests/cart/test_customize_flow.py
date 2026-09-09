"""Asking a dish's questions on WhatsApp — as a Flow, or as buttons.

TWO HALVES, AND THE SECOND IS THE ONE THAT MUST NOT ROT. The Flow is the nice
surface; the reply-button picker is what a diner gets when a WABA has no
customize flow, when a dish asks more questions than the slots hold, and when
Meta refuses the flow at SEND time with `(#139000) Blocked by Integrity` —
which arrives after the surface was already chosen. `_send_cart` learned that
lesson for the cart; this file is where the customization path is held to it.

The structural half re-uses the validator idea from `test_order_flow.py`: Flow
JSON is checked by Meta on upload and nowhere else, so every `${data.x}` that
resolves and every empty string that does not exist is checked here, for free,
on every commit.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import select

from app.chat import customize as customizemod
from app.chat import navigation, render
from app.models.cart import CartItem
from app.models.menu_option import MAX_GROUPS, MenuOption, MenuOptionGroup

DINER = "919876543210"

_REF = re.compile(r"\$\{(data|form)\.([A-Za-z0-9_]+)\}")


def _strings(node):
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [s for v in node.values() for s in _strings(v)]
    if isinstance(node, list):
        return [s for v in node for s in _strings(v)]
    return []


def _components(node):
    if isinstance(node, dict):
        found = [node] if "type" in node else []
        return found + [c for v in node.values() for c in _components(v)]
    if isinstance(node, list):
        return [c for v in node for c in _components(v)]
    return []


class _Account:
    def __init__(self, flow_id="1549752520286379"):
        self.customize_flow_id = flow_id
        self.cart_flow_id = None


async def _group(db, restaurant, item, title, *, min_select=0, max_select=1, options=()):
    group = MenuOptionGroup(
        restaurant_id=restaurant.id,
        menu_item_id=item.id,
        title=title,
        min_select=min_select,
        max_select=max_select,
    )
    db.add(group)
    await db.commit()
    await db.refresh(group)
    for order, spec in enumerate(options):
        name, delta = spec[0], spec[1]
        extra = spec[2] if len(spec) > 2 else {}
        db.add(
            MenuOption(
                restaurant_id=restaurant.id,
                group_id=group.id,
                name=name,
                price_delta_paise=delta,
                sort_order=order,
                **extra,
            )
        )
    await db.commit()
    from app.cart.options import groups_for

    return next(g for g in await groups_for(db, item.id) if g.id == group.id)


def _ids(payload):
    action = payload.get("interactive", {}).get("action", {})
    out = [b["reply"]["id"] for b in action.get("buttons", [])]
    for section in action.get("sections", []):
        out += [row["id"] for row in section["rows"]]
    return out


def _titles(payload):
    action = payload.get("interactive", {}).get("action", {})
    out = [b["reply"]["title"] for b in action.get("buttons", [])]
    for section in action.get("sections", []):
        out += [row["title"] for row in section["rows"]]
    return out


# --------------------------------------------------- the shape Meta accepts


def test_the_flow_declares_a_slot_pool_of_each_kind():
    """A component is a radio or a checkbox and cannot become the other.

    The tempting alternative — one CheckboxGroup pool with its cardinality
    bound to `${data.*}` — is unproven in a file only Meta's uploader
    validates. Two pools, one visible per pair.
    """
    flow = customizemod.flow_json()
    names = {
        c["name"]
        for c in _components(flow["screens"][0]["layout"])
        if c.get("name") and c.get("type") != "Form"
    }

    assert {f"r{n}" for n in range(1, MAX_GROUPS + 1)} <= names
    assert {f"c{n}" for n in range(1, MAX_GROUPS + 1)} <= names
    kinds = {
        c["type"]
        for c in _components(flow["screens"][0]["layout"])
        if c.get("type") in ("RadioButtonsGroup", "CheckboxGroup")
    }
    assert kinds == {"RadioButtonsGroup", "CheckboxGroup"}


def test_every_reference_resolves_and_nothing_is_empty():
    """`INVALID_SCREEN_DYNAMIC_DATA` and the 6.0 empty-string rule, offline."""
    flow = customizemod.flow_json()
    screen = flow["screens"][0]
    declared = set(screen["data"])
    names = {
        c["name"]
        for c in _components(screen["layout"])
        if c.get("name") and c.get("type") != "Form"
    }

    for text in _strings(screen):
        for kind, name in _REF.findall(text):
            assert name in (declared if kind == "data" else names), f"{kind}.{name}"

    for component in _components(flow):
        for key, value in component.items():
            if isinstance(value, str):
                assert value.strip(), f"{component.get('type')}.{key}"


def test_the_flow_has_no_endpoint_contract():
    """Static, like its sibling. `data_api_version` would promise a server."""
    flow = customizemod.flow_json()

    assert "data_api_version" not in flow
    assert "data_exchange" not in " ".join(_strings(flow))
    assert flow["screens"][0]["terminal"] is True


# ------------------------------------------------------- the per-dish data


async def test_a_single_and_a_multi_group_land_in_different_pools(
    db, restaurant, menu
):
    item = menu["chicken_biryani"]
    size = await _group(
        db, restaurant, item, "Size", min_select=1, options=(("Regular", 0),)
    )
    sauces = await _group(
        db, restaurant, item, "Sauces", max_select=2,
        options=(("Peri peri", 4000), ("Garlic", 2000)),
    )

    built = customizemod.screen_data(item, [size, sauces])

    assert built["data"]["g1_single"] is True and built["data"]["g1_multi"] is False
    assert built["data"]["g2_single"] is False and built["data"]["g2_multi"] is True
    # Both slots of a pair map to the same group, because only one was rendered
    # and the submission has to be readable either way.
    assert built["slots"]["r1"] == size.id and built["slots"]["c1"] == size.id
    assert built["slots"]["r2"] == sauces.id


async def test_a_price_rides_the_option_label_and_nothing_else(
    db, restaurant, menu
):
    """The diner sees what it costs; the submission carries ids alone."""
    item = menu["chicken_biryani"]
    sauces = await _group(
        db, restaurant, item, "Sauces", max_select=2,
        options=(("Peri peri", 4000), ("Chipotle", 0)),
    )

    built = customizemod.screen_data(item, [sauces])

    titles = [o["title"] for o in built["data"]["g1_options"]]
    assert titles[0].startswith("Peri peri") and "40" in titles[0]
    # A free option says nothing — "+₹0" reads as a charge that did not happen.
    assert titles[1] == "Chipotle"
    assert all(set(o) == {"id", "title"} for o in built["data"]["g1_options"])


async def test_a_required_group_is_not_pre_answered_for_the_diner(
    db, restaurant, menu
):
    """THE DECISION THIS FEATURE WAS PLANNED AROUND.

    Pre-selecting the first option would make "required" mean "you got Regular
    because you did not look". Only an option the RESTAURANT marked as default
    is ticked.
    """
    item = menu["chicken_biryani"]
    size = await _group(
        db, restaurant, item, "Size", min_select=1,
        options=(("Regular", 0), ("Large", 6000)),
    )

    built = customizemod.screen_data(item, [size])

    assert built["data"]["g1_init"] == customizemod.EMPTY


async def test_a_restaurants_own_default_is_pre_ticked(db, restaurant, menu):
    item = menu["chicken_biryani"]
    size = await _group(
        db, restaurant, item, "Size", min_select=1,
        options=(("Regular", 0, {"is_default": True}), ("Large", 6000)),
    )

    built = customizemod.screen_data(item, [size])

    assert built["data"]["g1_init"] == str(size.options[0].id)


async def test_a_sold_out_option_is_not_offered(db, restaurant, menu):
    """Dropped rather than shown disabled: a Flow cannot say why a choice is
    greyed out, and `price_options` would refuse it anyway."""
    item = menu["chicken_biryani"]
    sauces = await _group(
        db, restaurant, item, "Sauces", max_select=2,
        options=(("Peri peri", 4000), ("Garlic", 2000, {"available": False})),
    )

    built = customizemod.screen_data(item, [sauces])

    assert [o["title"] for o in built["data"]["g1_options"]] == ["Peri peri  +₹40"]


@pytest.mark.parametrize(
    "response,expected_keys",
    [
        ({"r1": "7"}, 1),
        ({"c1": ["7", "9"]}, 1),           # a checkbox submits a list
        ({"r1": "7", "c1": []}, 1),        # the hidden twin arrives empty
        ({"r1": "", "c1": []}, 0),
        ({}, 0),
    ],
)
def test_a_submission_is_read_from_whichever_slot_carries_it(
    response, expected_keys
):
    read = customizemod.read_response(response, {"r1": 3, "c1": 3})

    assert len(read) == expected_keys


def test_a_forged_submission_yields_nothing_readable():
    """Every value is a claim. `price_options` then refuses what it cannot own."""
    read = customizemod.read_response(
        {"r1": "../../etc", "c1": ["not-an-id"]}, {"r1": 3, "c1": 3}
    )

    assert read == {}


# ----------------------------------------------------------- the entry card


async def test_a_dish_with_questions_is_shown_not_added(db, restaurant, menu):
    """The rule `_item` has always followed, now for any question.

    A diner who abandons the card must not end up with a line they never
    confirmed.
    """
    item = menu["chicken_biryani"]
    await _group(db, restaurant, item, "Sauces", options=(("Peri peri", 4000),))

    replies = await navigation.MenuNavigation(db).handle(
        restaurant, DINER, f"{render.ITEM}:{item.slug}"
    )

    assert (await db.execute(select(CartItem))).scalars().all() == []
    assert f"{render.OPT}:{render.OPT_GO}:{item.slug}" in _ids(replies[0])


async def test_as_it_comes_is_withheld_when_a_group_is_required(
    db, restaurant, menu
):
    """"Required" means there is nothing coherent to default to."""
    item = menu["chicken_biryani"]
    await _group(
        db, restaurant, item, "Size", min_select=1, options=(("Regular", 0),)
    )

    replies = await navigation.MenuNavigation(db).handle(
        restaurant, DINER, f"{render.ITEM}:{item.slug}"
    )

    ids = _ids(replies[0])
    assert f"{render.OPT}:{render.OPT_GO}:{item.slug}" in ids
    assert f"{render.OPT}:{render.OPT_ASIS}:{item.slug}" not in ids


async def test_as_it_comes_adds_the_restaurants_defaults(db, restaurant, menu):
    item = menu["chicken_biryani"]
    sauces = await _group(
        db, restaurant, item, "Sauces", max_select=2,
        options=(("Peri peri", 4000, {"is_default": True}), ("Garlic", 2000)),
    )

    await navigation.CustomizeFlow(db).handle(
        _Account(), restaurant, DINER, f"{render.OPT}:{render.OPT_ASIS}:{item.slug}"
    )

    line = (await db.execute(select(CartItem))).scalars().one()
    assert line.options_paise == 4000
    assert line.customizations == {str(sauces.id): str(sauces.options[0].id)}


async def test_a_dish_with_no_questions_is_added_directly(db, restaurant, menu):
    """Unchanged behaviour for the overwhelming majority of dishes."""
    replies = await navigation.MenuNavigation(db).handle(
        restaurant, DINER, f"{render.ITEM}:{menu['butter_naan'].slug}"
    )

    assert (await db.execute(select(CartItem))).scalars().all()
    assert "Your order" in str(replies)
    assert "Add items" in str(replies)


# -------------------------------------------------------------- the flow


async def test_tapping_choose_options_sends_the_flow(db, restaurant, menu):
    item = menu["chicken_biryani"]
    await _group(db, restaurant, item, "Sauces", options=(("Peri peri", 4000),))

    replies = await navigation.CustomizeFlow(db).handle(
        _Account(), restaurant, DINER, f"{render.OPT}:{render.OPT_GO}:{item.slug}"
    )

    params = replies[0]["interactive"]["action"]["parameters"]
    assert params["flow_id"] == "1549752520286379"
    assert params["flow_action_payload"]["screen"] == customizemod.SCREEN
    # The token is minted per send and stored — it is the only thing tying a
    # submission back to the dish it was rendered for.
    session = await navigation._session(db, restaurant.id, DINER)  # noqa: SLF001
    stored = navigation._slot(session, navigation.CUSTOMIZE_SLOT)
    assert stored, "the customize form has its own slot"
    assert stored["flow_token"] == params["flow_token"]
    assert stored["item_id"] == item.id


async def test_a_submission_prices_and_adds_the_dish(db, restaurant, menu):
    item = menu["chicken_biryani"]
    sauces = await _group(
        db, restaurant, item, "Sauces", max_select=2,
        options=(("Peri peri", 4000), ("Garlic", 2000)),
    )
    await navigation.CustomizeFlow(db).handle(
        _Account(), restaurant, DINER, f"{render.OPT}:{render.OPT_GO}:{item.slug}"
    )
    session = await navigation._session(db, restaurant.id, DINER)  # noqa: SLF001
    # `submitted()` takes the CUSTOMIZE slot's contents, not the whole
    # namespace — each form has its own key now.
    stored = navigation._slot(session, navigation.CUSTOMIZE_SLOT)

    await navigation.CustomizeFlow(db).submitted(
        restaurant,
        DINER,
        {"c1": [str(o.id) for o in sauces.options]},
        stored,
    )

    line = (await db.execute(select(CartItem))).scalars().one()
    assert line.options_paise == 6000
    assert line.unit_price_paise == item.price_paise


async def test_a_submission_naming_another_dishes_option_is_refused(
    db, restaurant, menu
):
    """The submission is a claim. `price_options` owns the refusal."""
    mine = menu["chicken_biryani"]
    await _group(db, restaurant, mine, "Sauces", options=(("Peri peri", 4000),))
    theirs = await _group(
        db, restaurant, menu["paneer_tikka"], "Sauces", options=(("Mint", 3000),)
    )
    await navigation.CustomizeFlow(db).handle(
        _Account(), restaurant, DINER, f"{render.OPT}:{render.OPT_GO}:{mine.slug}"
    )
    session = await navigation._session(db, restaurant.id, DINER)  # noqa: SLF001
    # `submitted()` takes the CUSTOMIZE slot's contents, not the whole
    # namespace — each form has its own key now.
    stored = navigation._slot(session, navigation.CUSTOMIZE_SLOT)

    replies = await navigation.CustomizeFlow(db).submitted(
        restaurant, DINER, {"r1": str(theirs.options[0].id)}, stored
    )

    assert (await db.execute(select(CartItem))).scalars().all() == []
    assert "Sauces" in str(replies)


# ------------------------------------------------------ the button fallback


async def test_no_flow_configured_falls_back_to_buttons(db, restaurant, menu):
    """A WABA with no customize flow still takes orders."""
    item = menu["chicken_biryani"]
    await _group(
        db, restaurant, item, "Sauces",
        options=(("Peri peri", 4000), ("Garlic", 2000)),
    )

    replies = await navigation.CustomizeFlow(db).handle(
        _Account(flow_id=None),
        restaurant,
        DINER,
        f"{render.OPT}:{render.OPT_GO}:{item.slug}",
    )

    assert replies[0]["interactive"]["type"] == "button"
    assert all(
        i.startswith(f"{render.OPT}:{render.OPT_PICK}:") for i in _ids(replies[0])
    )


async def test_the_picker_chains_one_question_per_turn(db, restaurant, menu):
    """Three buttons is WhatsApp's ceiling, so a dish asking twice takes two
    turns — the shape `app/catalog/intake.py` already uses for spice."""
    item = menu["chicken_biryani"]
    size = await _group(
        db, restaurant, item, "Size", min_select=1,
        options=(("Regular", 0), ("Large", 6000)),
    )
    sauces = await _group(
        db, restaurant, item, "Sauces", options=(("Peri peri", 4000),)
    )
    flow = navigation.CustomizeFlow(db)
    await flow.handle(
        _Account(flow_id=None),
        restaurant,
        DINER,
        f"{render.OPT}:{render.OPT_GO}:{item.slug}",
    )

    second = await flow.handle(
        _Account(flow_id=None),
        restaurant,
        DINER,
        f"{render.OPT}:{render.OPT_PICK}:{size.id}:{size.options[1].id}",
    )
    # Still nothing in the cart — the dish is not added until every question
    # has an answer.
    assert (await db.execute(select(CartItem))).scalars().all() == []
    assert "Sauces" in str(second)

    await flow.handle(
        _Account(flow_id=None),
        restaurant,
        DINER,
        f"{render.OPT}:{render.OPT_PICK}:{sauces.id}:{sauces.options[0].id}",
    )

    line = (await db.execute(select(CartItem))).scalars().one()
    assert line.options_paise == 6000 + 4000


async def test_double_tapping_the_last_question_adds_once(db, restaurant, menu):
    item = menu["chicken_biryani"]
    sauces = await _group(
        db, restaurant, item, "Sauces", options=(("Peri peri", 4000),)
    )
    flow = navigation.CustomizeFlow(db)
    await flow.handle(
        _Account(flow_id=None),
        restaurant,
        DINER,
        f"{render.OPT}:{render.OPT_GO}:{item.slug}",
    )
    tap = f"{render.OPT}:{render.OPT_PICK}:{sauces.id}:{sauces.options[0].id}"

    await flow.handle(_Account(flow_id=None), restaurant, DINER, tap)
    await flow.handle(_Account(flow_id=None), restaurant, DINER, tap)

    assert len((await db.execute(select(CartItem))).scalars().all()) == 1


async def test_a_group_with_many_options_becomes_a_list(db, restaurant, menu):
    """Buttons cap at three; a list holds ten."""
    item = menu["chicken_biryani"]
    await _group(
        db, restaurant, item, "Sauces",
        options=tuple((f"Sauce {n}", n * 100) for n in range(5)),
    )

    replies = await navigation.CustomizeFlow(db).handle(
        _Account(flow_id=None),
        restaurant,
        DINER,
        f"{render.OPT}:{render.OPT_GO}:{item.slug}",
    )

    assert replies[0]["interactive"]["type"] == "list"


async def test_more_groups_than_slots_uses_buttons(db, restaurant, menu):
    """`fits` is the same idea as `flow.fits` — too big for the form is a
    reason to use the older surface, not an error."""
    item = menu["chicken_biryani"]
    for n in range(MAX_GROUPS + 1):
        await _group(db, restaurant, item, f"Q{n}", options=(("A", 0),))

    replies = await navigation.CustomizeFlow(db).handle(
        _Account(), restaurant, DINER, f"{render.OPT}:{render.OPT_GO}:{item.slug}"
    )

    assert replies[0]["interactive"]["type"] in ("button", "list")


async def test_the_photo_is_not_sent_twice_when_nothing_was_ticked(
    db, restaurant, menu
):
    """⚠️ THE DINER SAW THE PICTURE ON THE CUSTOMIZATION CARD ALREADY.

    `_add` skipped the photo "when there was no customization step", but it
    inferred that from `selection` being empty — and `{}` is exactly what an
    all-optional dish produces when the diner ticks nothing. They had seen the
    card, whose `header_image` IS the photo, and got it again.
    """
    item = menu["chicken_biryani"]
    await _group(
        db, restaurant, item, "Extras", min_select=0,
        options=(("Raita", 2000),),
    )

    replies = await navigation.MenuNavigation(db)._add(  # noqa: SLF001
        restaurant, DINER, item, {}, card_shown=True
    )

    images = [r for r in replies if r.get("type") == "image"]
    assert images == [], "the card already carried it"


async def test_a_plain_tap_still_gets_the_photo(db, restaurant, menu):
    """The control: a dish with no options was never shown a card."""
    item = menu["chicken_biryani"]

    replies = await navigation.MenuNavigation(db)._add(  # noqa: SLF001
        restaurant, DINER, item
    )

    assert any(r.get("type") == "image" for r in replies) or not item.image_url
