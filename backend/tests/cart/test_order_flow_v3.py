"""The consolidated checkout form: options, quantities, address, confirmation.

The design claim is that "options if applicable" needs no construct Flow JSON
has not already proven — the conditional lives in the ENTRY SCREEN and in the
endpoint's reply, not in an `If`.
"""

import json
from types import SimpleNamespace

import pytest

from app.cart.service import CartService
from app.chat import customize as customizemod
from app.chat import order_flow_v3 as v3
from app.core.config import settings
from app.models.menu_option import MAX_GROUPS
from tests.cart.conftest import DINER
from tests.cart.test_customize_flow import _group


@pytest.fixture(autouse=True)
def on(monkeypatch):
    monkeypatch.setattr(settings, "ordering_flow_v3_enabled", True)
    monkeypatch.setattr(settings, "ordering_pilot_restaurant_ids", [])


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
        v3.CART, v3.OPTIONS, v3.ADDRESS, v3.COLLECT, v3.CONFIRM
    ]
    # COLLECT hands off like the rest — it is the consent half of ADDRESS, and
    # CONFIRM is still the only terminal screen.
    for name in (v3.OPTIONS, v3.CART, v3.COLLECT):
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
    account = SimpleNamespace(cart_flow_v3_id="v3-flow", restaurant_id=restaurant.id)

    offered = await v3.offer(db, account, restaurant, DINER)

    params = offered["interactive"]["action"]["parameters"]
    assert params["flow_action"] == "data_exchange"
    # ⚠️ NO ACTION PAYLOAD AT ALL. Meta rejects the key's presence alongside
    # data_exchange; the entry screen rides on the session instead.
    assert "flow_action_payload" not in params
    assert entry_screen(await _slot(db, restaurant)) == v3.CART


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

    assert roots == [v3.CART], (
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
    account = SimpleNamespace(cart_flow_v3_id="v3-flow", restaurant_id=restaurant.id)

    offered = await v3.offer(db, account, restaurant, DINER)

    params = offered["interactive"]["action"]["parameters"]
    assert "flow_action_payload" not in params
    # ⚠️ CART, EVEN THOUGH THIS CART ASKS A QUESTION. The entry is not a
    # choice any more — it is the routing model's only root. OPTIONS is where
    # `exchange` sends them next.
    assert entry_screen(await _slot(db, restaurant)) == v3.CART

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
    account = SimpleNamespace(cart_flow_v3_id="v3-flow", restaurant_id=restaurant.id)

    await v3.offer(db, account, restaurant, DINER)

    assert entry_screen(await _slot(db, restaurant)) == v3.CART


async def test_it_stays_a_draft_until_someone_says_it_is_published(
    db, restaurant, menu, monkeypatch
):
    """⚠️ §103's rule. A published flow can never be edited."""
    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 4)
    account = SimpleNamespace(cart_flow_v3_id="v3-flow", restaurant_id=restaurant.id)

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


@pytest.mark.parametrize("screen", ["CART", "OPTIONS", "ADDRESS", "CONFIRM"])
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
    account = SimpleNamespace(cart_flow_v3_id="flow-abc", restaurant_id=restaurant.id)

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
    account = SimpleNamespace(cart_flow_v3_id="flow-abc", restaurant_id=restaurant.id)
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
    account = SimpleNamespace(cart_flow_v3_id="flow-abc", restaurant_id=restaurant.id)

    await v3.offer(db, account, restaurant, DINER)

    assert (await _slot(db, restaurant))["flow_id"] == "flow-abc"
