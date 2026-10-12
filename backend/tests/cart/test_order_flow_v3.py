"""The consolidated checkout form: options, quantities, address, confirmation.

The design claim is that "options if applicable" needs no construct Flow JSON
has not already proven — the conditional lives in the ENTRY SCREEN and in the
endpoint's reply, not in an `If`.
"""

import json
from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.cart.service import CartService
from app.chat import customize as customizemod
from app.chat import order_flow_v3 as v3
from app.core.config import settings
from app.models.menu_option import MAX_GROUPS
from app.models.order import FulfilmentMode
from tests.cart.conftest import DINER
from tests.cart.test_customize_flow import _group

#: A number that HAS a Flow encryption key registered. §231 declines every
#: endpoint-backed flow without one: Meta encrypts the exchange with whatever
#: key the sending number holds, and with none nothing can read the request.
_KEYED = datetime(2026, 10, 1, tzinfo=UTC)


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setattr(settings, "ordering_flow_v3_enabled", True)


def entry_screen(db_session_slot):
    """Where `offer` recorded that the form should open.

    ⚠️ NOT THE SEND PAYLOAD. A `data_exchange` flow carries no
    `flow_action_payload` at all — Meta rejects the key's presence — so the
    entry screen travels on the session and is rebuilt by the endpoint's INIT
    reply. See `tests/channels/test_flow_payload.py`.
    """
    return db_session_slot.get("screen")


def screens(definition):
    return {s["id"]: s for s in definition["screens"]}


def test_no_unproven_construct_reaches_the_definition():
    """⚠️ `If` and dynamic min/max were refused twice. They stay refused.

    A published flow can never be edited, so a construct that turns out not to
    render is permanent. This walks the whole tree rather than trusting review.
    """
    raw = json.dumps(v3.flow_json())
    assert '"If"' not in raw
    assert "min-selected-items" not in raw
    assert "max-selected-items" not in raw


def test_every_screen_hands_off_to_the_endpoint_except_the_last():
    definition = v3.flow_json()
    found = screens(definition)
    assert list(definition["routing_model"]) == [
        v3.SECTIONS, v3.ITEMS, v3.CART, v3.OPTIONS, v3.ADDRESS, v3.COLLECT,
        v3.CONFIRM,
    ]
    # COLLECT hands off like the rest — it is the consent half of ADDRESS, and
    # CONFIRM is still the only terminal screen.
    for name in (v3.SECTIONS, v3.ITEMS, v3.OPTIONS, v3.CART, v3.COLLECT):
        footer = found[name]["layout"]["children"][0]["children"][-1]
        assert footer["on-click-action"]["name"] == "data_exchange"
    assert found[v3.CONFIRM].get("terminal") is True


def test_visibility_is_a_plain_boolean_everywhere():
    """The pooled-slot trick only works if `visible` binds to data, not logic."""
    for screen in v3.flow_json()["screens"]:
        for child in screen["layout"]["children"][0]["children"]:
            visible = child.get("visible")
            if visible is not None:
                assert visible.startswith("${data."), visible


async def test_a_cart_that_asks_nothing_opens_on_quantities(
    db, restaurant, menu
):
    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 4)
    account = SimpleNamespace(
        cart_flow_v3_id="v3-flow", restaurant_id=restaurant.id,
        flow_key_uploaded_at=_KEYED,
    )

    offered = await v3.offer(db, account, restaurant, DINER)

    params = offered["interactive"]["action"]["parameters"]
    assert params["flow_action"] == "data_exchange"
    # ⚠️ NO ACTION PAYLOAD AT ALL. Meta rejects the key's presence alongside
    # data_exchange; the entry screen rides on the session instead.
    assert "flow_action_payload" not in params
    # ⚠️ SECTIONS, NOT CART, SINCE THE MENU MOVED INSIDE THE FORM. A cart built
    # in the chat opens on the section list too — it is the only root Meta will
    # accept — and `sections_data` makes that read as "add more, or review".
    assert entry_screen(await _slot(db, restaurant)) == v3.SECTIONS


def test_exactly_one_screen_is_a_root():
    """⚠️ THE BUG THAT COST A PUBLISHED FLOW OBJECT.

        The first screen -[CART] that was provided with response already have
        incoming nodes found in the routing model

    Meta accepts an INIT reply only for a screen with NO incoming edges. The
    first cut routed OPTIONS -> CART, so CART — the screen a cart with no
    questions has to open on — could never be the first. "Choose the entry
    screen at send time" is only expressible when every candidate is a root,
    and that was never checked because nothing local could check it.
    """
    definition = v3.flow_json()
    reachable = {
        target
        for targets in definition["routing_model"].values()
        for target in targets
    }
    roots = [s["id"] for s in definition["screens"] if s["id"] not in reachable]

    assert roots == [v3.SECTIONS], (
        "exactly one root, and it must be the screen INIT answers with"
    )


async def test_a_dish_with_questions_reaches_them_from_the_cart(
    db, restaurant, menu
):
    spice = await _group(
        db, restaurant, menu["chicken_biryani"], "Spice", min_select=1, max_select=1,
        options=[("Mild", 0), ("Hot", 2000)],
    )
    from app.cart.options import groups_for

    groups = await groups_for(db, menu["chicken_biryani"].id)
    chosen = next(g for g in groups if g.id == spice.id).options[0]
    await CartService(db).add_item(
        restaurant.id, DINER, menu["chicken_biryani"].id, 2,
        {str(spice.id): str(chosen.id)},
    )
    account = SimpleNamespace(
        cart_flow_v3_id="v3-flow", restaurant_id=restaurant.id,
        flow_key_uploaded_at=_KEYED,
    )

    offered = await v3.offer(db, account, restaurant, DINER)

    params = offered["interactive"]["action"]["parameters"]
    assert "flow_action_payload" not in params
    # ⚠️ SECTIONS, EVEN THOUGH THIS CART ASKS A QUESTION. The entry is not a
    # choice any more — it is the routing model's only root. OPTIONS is where
    # `exchange` sends them, three screens later.
    assert entry_screen(await _slot(db, restaurant)) == v3.SECTIONS

    # The options screen itself is built on the way out of CART.
    pairs = await v3.cart_groups(db, restaurant.id, DINER)
    data, slots = v3.options_data(pairs)
    # A single-select group renders as the radio and hides its checkbox twin.
    titles = [data[f"g{n}_title"] for n in range(1, MAX_GROUPS + 1)]
    index = 1 + next(i for i, t in enumerate(titles) if t.endswith("Spice"))
    assert data[f"g{index}_single"] is True
    assert data[f"g{index}_multi"] is False
    # ⚠️ THE DISH NAME IS IN THE LABEL. "Spice" alone is ambiguous the moment
    # two dishes in one cart ask it.
    assert menu["chicken_biryani"].name in data[f"g{index}_title"]
    # What they already chose is pre-selected, not re-asked.
    assert data[f"g{index}_init"] == str(chosen.id)
    assert f"{customizemod.SINGLE}1" in slots


async def test_questions_that_overflow_the_pool_skip_the_screen(
    db, restaurant, menu, monkeypatch
):
    """More questions than slots means none of them — never a silent subset."""
    monkeypatch.setattr(v3, "fits", lambda pairs: False)
    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 4)
    account = SimpleNamespace(
        cart_flow_v3_id="v3-flow", restaurant_id=restaurant.id,
        flow_key_uploaded_at=_KEYED,
    )

    await v3.offer(db, account, restaurant, DINER)

    assert entry_screen(await _slot(db, restaurant)) == v3.SECTIONS


async def test_it_stays_a_draft_until_someone_says_it_is_published(
    db, restaurant, menu, monkeypatch
):
    """⚠️ §103's rule. A published flow can never be edited."""
    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 4)
    account = SimpleNamespace(
        cart_flow_v3_id="v3-flow", restaurant_id=restaurant.id,
        flow_key_uploaded_at=_KEYED,
    )

    offered = await v3.offer(db, account, restaurant, DINER)
    assert offered["interactive"]["action"]["parameters"]["mode"] == "draft"

    monkeypatch.setattr(settings, "ordering_flow_v3_published", True)
    offered = await v3.offer(db, account, restaurant, DINER)
    assert "mode" not in offered["interactive"]["action"]["parameters"]


async def test_setting_a_quantity_to_zero_removes_the_line(db, restaurant, menu):
    service = CartService(db)
    await service.add_item(restaurant.id, DINER, menu["butter_naan"].id, 4)
    line = await service.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)

    stored = {"slots": {"q1": line.id}}
    await v3._apply_quantities(db, restaurant.id, DINER, stored, {"q1": "0"})

    lines, _ = await v3._view(db, restaurant.id, DINER)
    assert menu["chicken_biryani"].name not in {line.name for line in lines}
    assert menu["butter_naan"].name in {line.name for line in lines}


async def _slot(db, restaurant):
    """The v3 slot `offer` wrote on this diner's session."""
    from app.chat.navigation import _session, _slot as read_slot

    return read_slot(await _session(db, restaurant.id, DINER), v3.SLOT)


# ------------------------------------- the data must match what is declared


def _dish(**kwargs):
    """A `MenuItem`-shaped row, as `items_data` reads one."""
    base = dict(
        id=7, name="Chicken Biryani", price_paise=32000, image_thumb_b64=None,
    )
    return SimpleNamespace(**{**base, **kwargs})


def _line(**kwargs):
    base = dict(
        name="Paneer Butter Masala", quantity=1, unit_price_paise=34000,
        cart_item_id=1, customizations={}, menu_item_id=7,
        line_total_paise=34000,
    )
    return SimpleNamespace(**{**base, **kwargs})


def _totals(**kwargs):
    """⚠️ THE REAL `CartTotals`, NOT A NAMESPACE THAT LOOKS LIKE ONE.

    It was a `SimpleNamespace` until README §146 added `unpriced_delivery` — a
    property every screen builder now reads — and a stub does not grow fields
    when the thing it imitates does. These tests exist to catch a screen being
    sent data its layout never declared; a fixture that cannot break when the
    data shape moves would have caught nothing.
    """
    from app.cart.service import CartTotals

    base = dict(
        subtotal_paise=42000, tax_paise=2100, delivery_paise=2000,
        service_paise=750, total_paise=46850, tax_included=False,
        item_count=1, meets_minimum=True, minimum_paise=0,
    )
    return CartTotals(**{**base, **kwargs})


@pytest.mark.parametrize(
    "screen", ["SECTIONS", "ITEMS", "CART", "OPTIONS", "ADDRESS", "CONFIRM"]
)
def test_every_screens_data_matches_what_it_declares(screen):
    """⚠️ A MISMATCH HERE IS "Something went wrong" ON SOMEBODY'S PHONE.

    A screen declares its data model; the endpoint answers with a dict. A key
    the screen declares and the endpoint omits — or the reverse — is not a
    validation error, because the JSON is perfectly valid. It exists only at
    the moment the endpoint replies, which is the one moment nothing in this
    suite was watching.

    Every other check on this flow passed while it was unopenable: the JSON
    validated, Meta accepted it, the preview rendered, the ladder chose it.
    This is the assertion that covers the gap between "well-formed" and
    "works".
    """
    from app.chat import order_flow_v2 as v2mod

    declared = {s["id"]: set(s["data"]) for s in v3.flow_json()["screens"]}
    produced = {
        "SECTIONS": lambda: v3.sections_data(
            SimpleNamespace(name="Bawarchi"),
            [(1, "Biryani", 6)],
            asks_mode=True,
            mode="",
            in_cart=0,
        ),
        "ITEMS": lambda: v3.items_data("Biryani", [_dish()], in_cart=0),
        "CART": lambda: v3.cart_data([_line()], _totals())[0],
        "OPTIONS": lambda: v3.options_data([])[0],
        "ADDRESS": lambda: v2mod.address_data(_totals(), [], "https://x/legal"),
        "CONFIRM": lambda: v2mod.confirm_data(
            heading="Confirm", resolved="Flat 4", total_line="Total ₹468.50",
            candidates=[],
        ),
    }[screen]()

    assert set(produced) == declared[screen], (
        f"missing {sorted(declared[screen] - set(produced))}, "
        f"extra {sorted(set(produced) - declared[screen])}"
    )


async def test_asking_to_check_out_twice_leaves_both_messages_answerable(
    db, restaurant, menu
):
    """⚠️ EVERY CHECKOUT MESSAGE BUT THE NEWEST USED TO BE A DEAD END.

    `flow_v2_token` is one column and `offer` minted a fresh token per send,
    so a diner who asked to check out twice had two "Place order" buttons and
    only the second resolved. The first reached the endpoint with a token
    matching no session and no order — no screen can be built for that, and
    the handset says "Something went wrong", which is exactly what a broken
    endpoint says.

    Rotation bought nothing: what stops a double submission is `submitted`
    clearing the token BEFORE it places anything, which is unchanged.
    """
    from app.chat.navigation import _session

    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 4)
    account = SimpleNamespace(
        cart_flow_v3_id="flow-abc", restaurant_id=restaurant.id,
        flow_key_uploaded_at=_KEYED,  # §231
    )

    first = await v3.offer(db, account, restaurant, DINER)
    second = await v3.offer(db, account, restaurant, DINER)

    parameters = "interactive", "action", "parameters"
    def _token(message):
        node = message
        for key in parameters:
            node = node[key]
        return node["flow_token"]

    assert _token(first) == _token(second)
    session = await _session(db, restaurant.id, DINER)
    assert session.flow_v2_token == _token(first)


async def test_a_reset_still_kills_every_open_form(db, restaurant, menu):
    """The token is reused, not immortal. `idle._forget` drops it, and after
    that no message in the chat resolves — which is the point of a reset."""
    from app.chat import idle
    from app.chat.navigation import _session

    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 4)
    account = SimpleNamespace(
        cart_flow_v3_id="flow-abc", restaurant_id=restaurant.id,
        flow_key_uploaded_at=_KEYED,  # §231
    )
    await v3.offer(db, account, restaurant, DINER)

    session = await _session(db, restaurant.id, DINER)
    idle._forget(session)  # noqa: SLF001 — the reset itself is what is asserted
    await db.commit()

    assert session.flow_v2_token is None


async def test_a_send_records_which_flow_object_it_used(db, restaurant, menu):
    """⚠️ A WHATSAPP FLOW MESSAGE LIVES IN THE CHAT FOREVER.

    It embeds the flow id it was sent with, so a message minted against a
    superseded object is tappable months later — and a published flow can
    never be corrected, only replaced. Without the id on the slot, the
    endpoint cannot tell "the current form" from "a form whose object was
    replaced", and the second is indistinguishable from a real bug: Meta
    refuses it with a routing error, the diner sees "Something went wrong",
    and whoever investigates finds a completely healthy endpoint.
    """
    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 4)
    account = SimpleNamespace(
        cart_flow_v3_id="flow-abc", restaurant_id=restaurant.id,
        flow_key_uploaded_at=_KEYED,  # §231
    )

    await v3.offer(db, account, restaurant, DINER)

    assert (await _slot(db, restaurant))["flow_id"] == "flow-abc"


# ------------------------------------------------- the SECTIONS/ITEMS screens
#
# §202 split §201's one screen in two: the sections on their own page, then the
# dishes in the one that was picked. Everything below is about that drill-down
# and the two things it must never do — drop a dish the diner ticked, or keep
# one nobody can ever place.


def _request(screen, data=None, action="data_exchange"):
    return SimpleNamespace(screen=screen, data=data or {}, action=action)


async def _session_for(db, restaurant):
    from app.chat.navigation import _session

    return await _session(db, restaurant.id, DINER)


def _account(restaurant):
    """The shared stand-in for a provisioned WABA.

    ⚠️ `flow_key_uploaded_at` IS NOT DECORATION (§231). v3 is endpoint-backed,
    Meta encrypts the exchange with whatever key the sending number holds, and
    `offer`/`browse` decline when there is none — so an account without it is
    one that cannot send, which is a different test.
    """
    return SimpleNamespace(
        cart_flow_v3_id="v3-flow", restaurant_id=restaurant.id,
        flow_key_uploaded_at=_KEYED,
    )


async def _section_id(db, restaurant, title="Mains"):
    sections = await v3.menu_sections(db, restaurant.id)
    return next(sid for sid, name, _ in sections if name == title)


async def _pick(db, restaurant, session, dish_ids, *, title="Mains", mode=None):
    """Drive both menu screens: choose a section, then tick dishes in it.

    Two exchanges, because that is what a diner does now — the §201 shape took
    one submission for the whole menu and this is the cost the drill-down pays.
    """
    answers = {"section": str(await _section_id(db, restaurant, title))}
    if mode is not None:
        answers["mode"] = mode
    first = await v3.exchange(
        db, _account(restaurant), session, _request(v3.SECTIONS, answers)
    )
    second = await v3.exchange(
        db,
        _account(restaurant),
        session,
        _request(v3.ITEMS, {"picked": [str(i) for i in dish_ids]}),
    )
    return first, second


async def test_the_sections_page_lists_sections_and_no_dishes(
    db, restaurant, menu
):
    """⚠️ §201 PUT EVERY CATEGORY ON ONE SCREEN AND IT WAS LONG.

    A diner who wants a biryani read the breads, the starters and the desserts
    on the way past. The first page is now the sections alone — with a count, so
    a row says how much is behind it — and no dish is loaded to build it.
    """
    from app.models.menu import MenuCategory, MenuItem

    breads = MenuCategory(
        restaurant_id=restaurant.id, slug="breads", title="Breads", sort_order=1
    )
    db.add(breads)
    await db.commit()
    await db.refresh(breads)
    db.add(
        MenuItem(
            category_id=breads.id, restaurant_id=restaurant.id, slug="roti",
            name="Tandoori Roti", price_paise=4000, available=True,
        )
    )
    await db.commit()

    sections = await v3.menu_sections(db, restaurant.id)
    data = v3.sections_data(
        restaurant, sections, asks_mode=False, mode="", in_cart=0
    )

    # The kitchen's own order, with counts rather than dishes.
    assert [(title, count) for _, title, count in sections] == [
        ("Mains", len(menu)), ("Breads", 1)
    ]
    assert [row["title"] for row in data["sections"]] == ["Mains", "Breads"]
    assert data["sections"][1]["description"] == "1 dish"
    assert data["sections"][0]["description"] == f"{len(menu)} dishes"
    # Nothing on this page names a dish.
    assert menu["chicken_biryani"].name not in json.dumps(data)


async def test_a_section_with_nothing_available_is_not_offered(
    db, restaurant, menu
):
    """⚠️ IT WOULD LEAD TO AN `ITEMS` SCREEN WITH AN EMPTY `data-source` BEHIND A
    VISIBLE COMPONENT, which is one of §44's refusals."""
    from app.models.menu import MenuCategory

    empty = MenuCategory(
        restaurant_id=restaurant.id, slug="sides", title="Sides", sort_order=2
    )
    db.add(empty)
    await db.commit()

    titles = [title for _, title, _ in await v3.menu_sections(db, restaurant.id)]
    assert titles == ["Mains"]


async def test_picking_a_section_shows_that_sections_dishes(db, restaurant, menu):
    """The whole point of §202: select a section, see what is in it."""
    session = await _session_for(db, restaurant)

    reply = await v3.exchange(
        db, _account(restaurant), session,
        _request(v3.SECTIONS, {"section": str(await _section_id(db, restaurant))}),
    )

    assert reply["screen"] == v3.ITEMS
    assert reply["data"]["heading"] == "Mains"
    titles = {row["title"] for row in reply["data"]["dishes"]}
    assert titles == {item.name for item in menu.values()}
    # And the chosen section is remembered on the slot.
    assert (await _slot(db, restaurant))["section"] == await _section_id(
        db, restaurant
    )


async def test_a_section_from_another_tenant_shows_nothing(
    db, restaurant, other_restaurant, other_menu
):
    """⚠️ THE ID ARRIVES IN A FORM SUBMISSION. `section_dishes` is scoped by
    restaurant as well as by category, so a stranger's section is not a way to
    read a stranger's menu."""
    stranger = next(iter(other_menu.values()))
    session = await _session_for(db, restaurant)

    reply = await v3.exchange(
        db, _account(restaurant), session,
        _request(v3.SECTIONS, {"section": str(stranger.category_id)}),
    )

    # No ITEMS screen for a section this kitchen does not have — the cart is
    # always a legal answer, and answering SECTIONS again is a routing property
    # nobody here has established.
    assert reply["screen"] == v3.CART
    assert stranger.name not in json.dumps(reply["data"])


async def test_a_dish_whose_question_the_checkbox_cannot_ask_still_lands(
    db, restaurant, menu
):
    """⚠️ **THE BUG THIS SCREEN WOULD OTHERWISE HAVE SHIPPED.**

    `table_flow` adds each ticked dish with `add_item(..., 1)` inside a blanket
    `except`, so a dish carrying a REQUIRED question is refused by
    `price_options` and vanishes between the tap and the next screen — its own
    comment says so ("a dish whose options this screen cannot ask about"). On a
    short table menu that is survivable. As the front door for delivery, where
    half-and-full plates and spice levels are the norm, it is the diner's
    biryani disappearing.

    So it is added INCOMPLETE — `app/catalog/intake.py`'s precedent — and the
    question is asked one screen later.
    """
    spice = await _group(
        db, restaurant, menu["chicken_biryani"], "Spice",
        min_select=1, max_select=1, options=[("Mild", 0), ("Hot", 2000)],
    )
    assert spice.required

    session = await _session_for(db, restaurant)
    _, reply = await _pick(db, restaurant, session, [menu["chicken_biryani"].id])

    assert reply["screen"] == v3.CART
    lines, _ = await v3._view(db, restaurant.id, DINER)
    assert [line.name for line in lines] == ["Chicken Biryani"]
    assert [line.quantity for line in lines] == [1]
    from app.cart.options import unanswered_required

    outstanding = await unanswered_required(
        db, lines[0].menu_item_id, lines[0].customizations
    )
    assert [g.id for g in outstanding] == [spice.id]


async def test_the_question_it_could_not_ask_is_asked_on_the_next_screen(
    db, restaurant, menu
):
    """The other half: an incomplete line must reach OPTIONS, or `place_order`
    refuses the whole order on the last screen with no way back."""
    await _group(
        db, restaurant, menu["chicken_biryani"], "Spice",
        min_select=1, max_select=1, options=[("Mild", 0), ("Hot", 2000)],
    )
    session = await _session_for(db, restaurant)
    await _pick(db, restaurant, session, [menu["chicken_biryani"].id])

    reply = await v3.exchange(
        db, _account(restaurant), session, _request(v3.CART)
    )

    assert reply["screen"] == v3.OPTIONS
    titles = [reply["data"][f"g{n}_title"] for n in range(1, MAX_GROUPS + 1)]
    assert any(t.endswith("Spice") for t in titles)


async def test_an_outstanding_question_outranks_a_re_selection_in_the_pool(
    db, restaurant, menu
):
    """⚠️ THE POOL HOLDS SIX, AND WHAT IT DROPS MUST BE THE ANSWERED ONES.

    A cart built in the chat brings answered groups — the OPTIONS screen calls
    them re-selections and says so. A dish ticked on ITEMS brings an unanswered
    required one, and that is the difference between an order that can be placed
    and one that cannot.
    """
    service = CartService(db)
    for slug in ("mutton_biryani", "paneer_tikka"):
        answered = await _group(
            db, restaurant, menu[slug], "Spice",
            min_select=1, max_select=1, options=[("Mild", 0), ("Hot", 2000)],
        )
        await service.add_item(
            restaurant.id, DINER, menu[slug].id, 1,
            {str(answered.id): str(answered.options[0].id)},
        )
    outstanding = await _group(
        db, restaurant, menu["chicken_biryani"], "Heat",
        min_select=1, max_select=1, options=[("Mild", 0), ("Hot", 2000)],
    )

    session = await _session_for(db, restaurant)
    await _pick(db, restaurant, session, [menu["chicken_biryani"].id])
    questions = await v3.cart_questions(db, restaurant.id, DINER)

    assert [group.id for _, group in questions.outstanding] == [outstanding.id]
    assert questions.pool()[0][1].id == outstanding.id


async def test_more_required_questions_than_slots_drops_the_dish_by_name(
    db, restaurant, menu
):
    """⚠️ **KEEPING THE LINE WOULD COST THE DINER THE ORDER, NOT THE DISH.**

    `place_order` refuses an order with a required question outstanding. A cart
    holding more of them than the pool can ask fails on the LAST screen — after
    the address, after the consent ticks, with nothing naming the dish that did
    it. So the overflow is removed here, newest first, and the quantity screen
    says which dishes went.
    """
    from app.models.menu import MenuItem

    picked = []
    for n in range(MAX_GROUPS + 2):
        dish = MenuItem(
            category_id=menu["butter_naan"].category_id,
            restaurant_id=restaurant.id, slug=f"combo-{n}",
            name=f"Combo {n}", price_paise=20000, available=True,
        )
        db.add(dish)
        await db.commit()
        await db.refresh(dish)
        await _group(
            db, restaurant, dish, "Choose a side",
            min_select=1, max_select=1, options=[("Rice", 0), ("Roti", 0)],
        )
        picked.append(dish)

    session = await _session_for(db, restaurant)
    _, reply = await _pick(db, restaurant, session, [d.id for d in picked])

    lines, _ = await v3._view(db, restaurant.id, DINER)
    assert len(lines) == MAX_GROUPS
    assert "Combo 7" in reply["data"]["subheading"]
    assert "Combo 6" in reply["data"]["subheading"]
    questions = await v3.cart_questions(db, restaurant.id, DINER)
    assert len(questions.outstanding) <= MAX_GROUPS


async def test_the_sections_page_answers_the_fulfilment_question(
    db, restaurant, menu
):
    """⚠️ §183 SPENDS A WHOLE ROUND TRIP ON THIS BEFORE THE MENU APPEARS.

    Its argument is about the FIRST screen, not about a screen called MENU — so
    the radio moved here with the split, and the answer still lands before
    anything renders a total.
    """
    from app.models.restaurant import FulfilmentModes

    restaurant.fulfilment_modes = FulfilmentModes.both
    await db.commit()

    session = await _session_for(db, restaurant)
    await _pick(
        db, restaurant, session, [menu["butter_naan"].id], mode="takeaway"
    )

    cart = await CartService(db).get_cart(restaurant.id, DINER)
    assert cart.fulfilment_mode is FulfilmentMode.takeaway
    assert cart.fulfilment_chosen is True


async def test_a_mode_the_kitchen_does_not_offer_is_ignored(db, restaurant, menu):
    """A form submission is diner-supplied by the time it arrives, exactly as a
    reply id is — `navigation._offers` refuses a stale tap for this reason."""
    from app.models.restaurant import FulfilmentModes

    restaurant.fulfilment_modes = FulfilmentModes.delivery_only
    await db.commit()

    session = await _session_for(db, restaurant)
    await _pick(
        db, restaurant, session, [menu["butter_naan"].id], mode="takeaway"
    )

    cart = await CartService(db).get_cart(restaurant.id, DINER)
    assert cart.fulfilment_mode is not FulfilmentMode.takeaway
    data = v3.sections_data(
        restaurant, await v3.menu_sections(db, restaurant.id),
        asks_mode=restaurant.fulfilment_modes.asks(), mode="", in_cart=0,
    )
    assert data["mode_visible"] is False
    assert data["mode_options"] == []


async def test_a_tick_means_add_one_and_nothing_arrives_pre_ticked(
    db, restaurant, menu
):
    """⚠️ PRE-TICKING WHAT IS ALREADY IN THE CART WOULD ADD IT TWICE.

    A `CheckboxGroup` tick is "I want this", not "this is in my order" — so the
    screen carries no selection at all, and two passes over the same dish are
    two of it.
    """
    session = await _session_for(db, restaurant)
    for _ in range(2):
        await _pick(db, restaurant, session, [menu["butter_naan"].id])

    lines, _ = await v3._view(db, restaurant.id, DINER)
    assert [line.quantity for line in lines] == [2]

    data = v3.items_data("Mains", list(menu.values()), in_cart=2)
    assert not any("selected" in str(value) for value in data.values())
    assert "2 already in your order" in data["note"]
    assert data["review_label"] == "Review order · 2 items"


async def test_the_cart_says_how_to_add_from_another_section(
    db, restaurant, menu
):
    """⚠️ **THE DRILL-DOWN'S STATED COST, AND THE ONLY PLACE A DINER IS TOLD.**

    Nothing can navigate back to SECTIONS — it is the root, and Meta refuses an
    incoming edge on one. So a second section means a second opening of the
    form, which works only because `_send` REUSES a live token rather than
    rotating it: the message in the chat still resolves to this session.
    """
    session = await _session_for(db, restaurant)
    _, reply = await _pick(db, restaurant, session, [menu["butter_naan"].id])

    assert "another section" in reply["data"]["subheading"]


async def test_an_empty_order_says_how_to_get_back(db, restaurant, menu):
    """A diner who reviews an empty order has to be told the one thing that
    works, for the reason above."""
    session = await _session_for(db, restaurant)
    await v3.exchange(
        db, _account(restaurant), session,
        _request(v3.SECTIONS, {"section": str(await _section_id(db, restaurant))}),
    )
    reply = await v3.exchange(
        db, _account(restaurant), session, _request(v3.ITEMS, {})
    )

    assert reply["screen"] == v3.CART
    assert "tap the button again" in reply["data"]["subheading"]


async def test_browse_needs_no_cart_and_offer_still_does(db, restaurant, menu):
    """The two entries, and the only gate they do not share.

    `offer` is a checkout and needs something to check out. `browse` is a menu,
    which is exactly what a diner with no cart wants — and the minimum is still
    enforced where it always was, in `order_flow_v2.submitted`.
    """
    account = _account(restaurant)

    assert await v3.offer(db, account, restaurant, DINER) is None

    browsed = await v3.browse(db, account, restaurant, DINER)
    assert browsed is not None
    params = browsed["interactive"]["action"]["parameters"]
    assert params["flow_action"] == "data_exchange"
    assert params["flow_cta"] == "See the menu"
    assert entry_screen(await _slot(db, restaurant)) == v3.SECTIONS


async def test_a_fat_section_is_refused_at_send_not_on_the_screen(
    db, restaurant, menu, monkeypatch
):
    """⚠️ **THE DINER MUST NOT PICK A SECTION AND BE HANDED A SHORT VERSION.**

    ITEMS has no way back to choose a different one, so discovering a truncated
    section mid-form is a dead end. Refused, not truncated — `flow.py:fits`'
    rule, now asked of the fattest section rather than of the whole menu, which
    is why an ordinary full menu passes where §201's cap refused it.
    """
    monkeypatch.setattr(v3, "MAX_DISHES_PER_SECTION", 2)

    assert await v3.browse(db, _account(restaurant), restaurant, DINER) is None


async def test_a_menu_with_too_many_sections_falls_back(
    db, restaurant, menu, monkeypatch
):
    """The sections list is one dynamic `data-source`, so this is a judgement
    about a list on a phone rather than §201's structural eight."""
    monkeypatch.setattr(v3, "MAX_SECTIONS", 0)

    assert await v3.browse(db, _account(restaurant), restaurant, DINER) is None


async def test_pictures_are_dropped_before_dishes(db, restaurant, menu):
    """⚠️ THE BUDGET IS A TRANSFER BUDGET, AND DISHES ARE NOT WHAT IT SPENDS.

    `storage.thumbnail_b64` already settled the direction: "a menu row without a
    picture still sells food, and a Flow that Meta refuses sells none". It now
    buys more pictures per row than §201's did, because one section spends it
    rather than the whole menu.
    """
    dishes = list(menu.values())
    for item in dishes:
        item.image_thumb_b64 = "x" * 1000
    await db.commit()

    original = v3.THUMB_BUDGET_B64_BYTES
    try:
        v3.THUMB_BUDGET_B64_BYTES = 2500
        data = v3.items_data("Mains", dishes, in_cart=0)
    finally:
        v3.THUMB_BUDGET_B64_BYTES = original

    assert len(data["dishes"]) == len(dishes)
    assert sum(1 for dish in data["dishes"] if "image" in dish) == 2


async def test_a_forged_dish_id_is_refused_without_naming_it(
    db, restaurant, menu, other_restaurant, other_menu
):
    """⚠️ THE IDS ARRIVE IN A FORM SUBMISSION, SO A FORGED ONE IS REACHABLE.

    `_owned_menu_item` is what refuses to add it. Naming it on the next screen
    anyway would turn that refusal into a way to read another tenant's menu one
    dish at a time.
    """
    stranger = next(iter(other_menu.values()))

    session = await _session_for(db, restaurant)
    _, reply = await _pick(db, restaurant, session, [stranger.id])

    lines, _ = await v3._view(db, restaurant.id, DINER)
    assert lines == []
    assert stranger.name not in reply["data"]["subheading"]
    assert "One dish" in reply["data"]["subheading"]
