"""The order Flow — its JSON, its payload, and what comes back.

WHY THE FIRST HALF OF THIS FILE EXISTS. Flow JSON is validated by Meta, on
upload, and nowhere else. A dangling `${data.whatever}` is not a Python error, a
lint failure or a type error — it is a 200 response with `validation_errors` in
the body and a form that renders blank on somebody's phone. `test_every_*`
below walks the generated JSON and checks the invariants Meta's own error
catalogue describes (`INVALID_SCREEN_DYNAMIC_DATA`, `MISSING_REQUIRED_PROPERTY`,
the 6.0 empty-string rule), so those mistakes fail here instead of there.

It is not a substitute for uploading. It is the part that can be checked without
a network, on every commit, for free.

The second half is the behaviour: what the diner's answers mean. The rule that
runs through all of it is that **typed text beats the saved selection**, because
both controls are on screen at once — there is no endpoint to hide one when the
other is used — and the radio keeps its pre-selected value even after somebody
types over it.
"""

from __future__ import annotations

import re

import pytest
from sqlalchemy import select

from app.cart.service import CartService
from app.chat import flow as flowmod
from app.chat import navigation, render
from app.chat.address import AddressBook
from app.chat.places import AUTOCOMPLETE_URL, Places
from app.core.config import settings
from app.models.order import Order

DINER = "919876543210"
STRANGER = "919000000001"
HOME = "Flat 402, Sai Residency, Road No 5, Banjara Hills"
OFFICE = "3rd floor, Cyber Towers, Hitec City"

_SUGGESTION_BODY = {
    "suggestions": [
        {
            "placePrediction": {
                "placeId": "ChIJ_test",
                "text": {"text": HOME},
                "structuredFormat": {
                    "mainText": {"text": "Sai Residency"},
                    "secondaryText": {"text": "Road No 5, Banjara Hills"},
                },
            }
        }
    ]
}

_DETAILS_BODY = {
    "id": "ChIJ_test",
    "formattedAddress": "Sai Residency, Rd Number 5, Banjara Hills, Hyderabad",
    "location": {"latitude": 17.4239, "longitude": 78.4738},
    "addressComponents": [
        {"longText": "500034", "shortText": "500034", "types": ["postal_code"]},
    ],
}


def _fake_google(monkeypatch, *, found: bool = True) -> None:
    """Every `Places()` built during the test answers from canned JSON.

    `CartFlow.submitted` builds its own `Places()` internally — there is no
    way for a test to inject a fake instance the way
    `tests/cart/test_address_resolution.py` does through `AddressNavigation`'s
    constructor — so this patches at the class level, same technique
    `tests/cart/test_places_client.py` uses per-instance.
    """
    monkeypatch.setattr(settings, "google_places_api_key", "test-key")

    async def fake_call(self, method, url, *, json=None, params=None, fields=None):
        if not found:
            return {"suggestions": []}
        if url == AUTOCOMPLETE_URL:
            return _SUGGESTION_BODY
        return _DETAILS_BODY

    monkeypatch.setattr(Places, "_call", fake_call)

_REF = re.compile(r"\$\{(data|form)\.([A-Za-z0-9_]+)\}")


def _strings(node) -> list[str]:
    """Every string anywhere in the tree."""
    if isinstance(node, str):
        return [node]
    if isinstance(node, dict):
        return [s for v in node.values() for s in _strings(v)]
    if isinstance(node, list):
        return [s for v in node for s in _strings(v)]
    return []


def _components(node) -> list[dict]:
    if isinstance(node, dict):
        found = [node] if "type" in node else []
        return found + [c for v in node.values() for c in _components(v)]
    if isinstance(node, list):
        return [c for v in node for c in _components(v)]
    return []


@pytest.fixture
def json_flow() -> dict:
    return flowmod.flow_json()


@pytest.fixture
def screens(json_flow) -> dict[str, dict]:
    return {screen["id"]: screen for screen in json_flow["screens"]}


# ------------------------------------------------------- the shape Meta wants


def test_the_flow_has_a_cart_screen_then_a_terminal_address_screen(json_flow):
    ids = [screen["id"] for screen in json_flow["screens"]]

    assert ids == [flowmod.CART, flowmod.ADDRESS]
    assert json_flow["version"] == flowmod.FLOW_VERSION
    # Exactly one terminal screen, and it is the last one. A flow whose first
    # screen is terminal can be completed before the address is asked for.
    terminal = [s["id"] for s in json_flow["screens"] if s.get("terminal")]
    assert terminal == [flowmod.ADDRESS]


def test_there_is_no_endpoint_contract_anywhere_in_the_json(json_flow):
    """The whole architecture, asserted.

    `data_api_version` is what tells Meta this flow has a server behind it, and
    `data_exchange` is what calls it. Either one appearing here means somebody
    reintroduced the encryption stack this design exists to avoid — and it would
    fail at runtime, because no such endpoint is implemented.
    """
    text = " ".join(_strings(json_flow)) + " " + " ".join(json_flow.keys())

    assert "data_api_version" not in text
    assert "data_exchange" not in text
    assert "routing_model" not in json_flow


def test_every_data_reference_resolves_on_its_own_screen(screens):
    """`INVALID_SCREEN_DYNAMIC_DATA`, caught without a network.

    A `${data.x}` on a screen whose data model has no `x` is the single most
    likely mistake in a file this shape, and it is invisible until upload.
    """
    for screen_id, screen in screens.items():
        declared = set(screen.get("data") or {})
        for text in _strings(screen):
            for kind, name in _REF.findall(text):
                if kind == "data":
                    assert name in declared, (
                        f"{screen_id} references ${{data.{name}}} "
                        f"but declares {sorted(declared)}"
                    )


def test_every_form_reference_names_a_component_on_that_screen(screens):
    for screen_id, screen in screens.items():
        names = {
            component["name"]
            for component in _components(screen["layout"])
            if component.get("name") and component.get("type") != "Form"
        }
        for text in _strings(screen):
            for kind, name in _REF.findall(text):
                if kind == "form":
                    assert name in names, (
                        f"{screen_id} references ${{form.{name}}}, "
                        f"which is not a component on it"
                    )


def test_the_navigate_payload_fills_every_field_the_next_screen_declares(screens):
    """THE ONE BRIDGE BETWEEN SCREENS, and the thing most likely to rot.

    With no endpoint, a `navigate` payload is the only way data reaches the
    second screen. A field ADDRESS declares but CART does not forward renders
    empty on a real phone and is silent everywhere else.
    """
    footer = next(
        component
        for component in _components(screens[flowmod.CART]["layout"])
        if component.get("type") == "Footer"
    )
    action = footer["on-click-action"]

    assert action["name"] == "navigate"
    assert action["next"] == {"type": "screen", "name": flowmod.ADDRESS}
    assert set(action["payload"]) == set(screens[flowmod.ADDRESS]["data"])


def test_the_completion_payload_carries_the_quantities_and_the_address(screens):
    """What actually arrives in the `nfm_reply`."""
    footer = next(
        component
        for component in _components(screens[flowmod.ADDRESS]["layout"])
        if component.get("type") == "Footer"
    )
    action = footer["on-click-action"]

    assert action["name"] == "complete"
    keys = set(action["payload"])
    assert {f"q{n}" for n in range(1, flowmod.MAX_LINES + 1)} <= keys
    assert {"notes", "choice", "new_address", "house", "landmark", "save"} <= keys


def test_no_component_property_is_an_empty_string(json_flow):
    """Flow JSON 6.0 made "" invalid in component properties."""
    for component in _components(json_flow):
        for key, value in component.items():
            if isinstance(value, str):
                assert value.strip(), f"{component.get('type')}.{key} is empty"


def test_no_data_value_sent_to_a_diner_is_an_empty_string():
    """The sibling of the component-property rule, on the runtime side.

    Flow JSON 6.0 made empty string values invalid. `POST /messages` does not
    enforce it — it answers 200 with a message id for a payload full of them —
    so the failure lands on the diner's client, which is the one place nobody is
    watching. A cart with one line ships eight hidden slot labels and nine
    carried form fields; every one of them was "" until 2026-08-29.
    """
    built = flowmod.screen_data([_Line(41, "Biryani", 1, 32000)], _Totals(), [])

    empties = [k for k, v in built["data"].items() if isinstance(v, str) and not v]
    assert empties == [], f"empty string values: {empties}"


def test_component_names_are_unique_within_a_form(screens):
    """`DUPLICATE_FORM_COMPONENT_NAMES`."""
    for screen_id, screen in screens.items():
        names = [
            component["name"]
            for component in _components(screen["layout"])
            if component.get("name") and component.get("type") != "Form"
        ]
        assert len(names) == len(set(names)), f"{screen_id} repeats a name"


# ---------------------------------------------------------- the per-diner data


class _Line:
    def __init__(self, cart_item_id, name, quantity, unit_price_paise):
        self.cart_item_id = cart_item_id
        self.name = name
        self.quantity = quantity
        self.unit_price_paise = unit_price_paise
        self.customizations = {}


class _Totals:
    subtotal_paise = 32000
    # ⚠️ THE DOUBLE MUST CARRY EVERY FIELD THE REAL `CartTotals` DOES, or it
    # passes while the code under test would fail on a real one. It gained
    # `service_paise` when NOKVO's per-order fee did.
    service_paise = 750
    total_paise = 39500


class _Address:
    def __init__(self, id_, raw, label=None):
        self.id = id_
        self.raw = raw
        self.label = label
        self.house_number = None
        self.landmark = None

    @property
    def line(self):
        return self.raw


def test_the_slot_map_is_what_makes_a_submitted_quantity_mean_anything():
    lines = [_Line(41, "Chicken Biryani", 2, 32000), _Line(42, "Naan", 1, 6000)]

    built = flowmod.screen_data(lines, _Totals(), [])

    assert built["slots"] == {"q1": 41, "q2": 42}
    assert built["data"]["l1_visible"] is True
    assert built["data"]["l3_visible"] is False
    assert built["data"]["l1_qty"] == "2"


def test_a_diner_with_no_saved_address_gets_a_hidden_placeholder():
    """An empty `data-source` and an `init-values` pointing at "" are both
    shapes Meta dislikes. One inert row avoids each."""
    built = flowmod.screen_data([_Line(41, "Biryani", 1, 32000)], _Totals(), [])

    assert built["data"]["has_saved"] is False
    assert built["data"]["saved"] == [
        {
            "id": flowmod.NO_SAVED,
            "title": "No saved address",
            "description": "Type your address below",
        }
    ]
    assert built["data"]["default_choice"] == flowmod.NO_SAVED
    assert built["data"]["address_label"] == "Delivery address"


def test_saved_addresses_travel_in_the_payload_and_the_first_is_preselected():
    """One tap to reorder, which is the entire point of remembering."""
    saved = [_Address(7, HOME, "Home"), _Address(9, OFFICE)]

    built = flowmod.screen_data([_Line(41, "Biryani", 1, 32000)], _Totals(), saved)

    assert built["data"]["has_saved"] is True
    assert [row["id"] for row in built["data"]["saved"]] == ["7", "9"]
    assert built["data"]["saved"][0]["title"] == "Home"
    assert built["data"]["default_choice"] == "7"
    assert built["data"]["address_label"] == "Or send it somewhere else"


def test_the_saved_list_is_capped_at_what_the_payload_should_carry():
    saved = [_Address(i, f"Address {i}") for i in range(1, 12)]

    built = flowmod.screen_data([_Line(41, "B", 1, 100)], _Totals(), saved)

    assert len(built["data"]["saved"]) == flowmod.MAX_ADDRESSES


# --------------------------------------------------------- reading the answer


def test_typed_text_beats_the_preselected_saved_address():
    """THE RULE THAT LETS BOTH CONTROLS SHARE A SCREEN.

    The radio arrives pre-selected and nothing unselects it, so a diner who
    typed a new address would have it silently ignored if the selection won.
    """
    answer = flowmod.read_address({"choice": "7", "new_address": OFFICE})

    assert answer["typed"] == OFFICE
    assert answer["saved_id"] is None


def test_a_saved_selection_is_used_when_nothing_was_typed():
    answer = flowmod.read_address({"choice": "7", "new_address": "   "})

    assert answer["typed"] == ""
    assert answer["saved_id"] == 7


def test_the_placeholder_row_is_not_an_address():
    answer = flowmod.read_address({"choice": flowmod.NO_SAVED, "new_address": ""})

    assert answer["saved_id"] is None
    assert answer["typed"] == ""


def test_a_nonsense_choice_is_ignored_rather_than_raising():
    assert flowmod.read_address({"choice": "../../etc"})["saved_id"] is None


def test_the_address_is_remembered_unless_the_diner_says_otherwise():
    assert flowmod.read_address({})["save"] is True
    assert flowmod.read_address({"save": True})["save"] is True
    assert flowmod.read_address({"save": False})["save"] is False


# ------------------------------------------------------------- end to end


async def _flow_cart(db, restaurant, menu):
    """A cart, an offered flow, and the token it minted.

    `offer` takes the WhatsApp ACCOUNT, not the restaurant — `cart_flow_id`
    lives on `whatsapp_accounts` because a flow belongs to a WABA. A stub is
    enough here; the account row itself is exercised in
    `tests/channels/test_order_flow_provisioning.py`.
    """
    await CartService(db).add_item(
        restaurant.id, DINER, menu["chicken_biryani"].id, 1, None
    )

    account = type("_Account", (), {"cart_flow_id": "1529431942288376"})()
    await navigation.CartFlow(db).offer(account, restaurant, DINER)

    session = await navigation._session(db, restaurant.id, DINER)  # noqa: SLF001
    # The cart Flow has its own key on `pending_flow` now — see the
    # namespace comment in `navigation.py`. A customize form or an address
    # list can be open beside it without either destroying the other.
    return navigation._slot(session, navigation.CART_SLOT)["flow_token"]


async def test_a_typed_address_in_the_flow_with_no_google_key_asks_to_retype(
    db, restaurant, menu
):
    """⚠️ A Google-verified pick is now required — see the dated README entry
    reversing README §45's old rule. No key configured (the state a test
    environment is in by default) is no longer a reason to place the order
    with the verbatim text; the form has already closed, so the retry happens
    in chat."""
    token = await _flow_cart(db, restaurant, menu)

    replies = await navigation.CartFlow(db).submitted(
        restaurant,
        DINER,
        {"flow_token": token, "q1": "1", "new_address": HOME, "save": True},
    )

    assert (await db.execute(select(Order))).scalars().all() == []
    assert "couldn't find that address" in replies[0]["text"]["body"]


async def test_a_typed_address_in_the_flow_with_google_candidates_asks_to_confirm(
    db, restaurant, menu, monkeypatch
):
    """THE SAME RESOLVER THE CHAT PATH USES — an address typed into the Flow
    gets Google's candidates exactly as one sent as a message does
    (`navigation.py`'s `CartFlow.submitted`). No order until the diner
    confirms which one is theirs."""
    _fake_google(monkeypatch)
    token = await _flow_cart(db, restaurant, menu)

    replies = await navigation.CartFlow(db).submitted(
        restaurant,
        DINER,
        {"flow_token": token, "q1": "1", "new_address": HOME, "save": True},
    )

    assert (await db.execute(select(Order))).scalars().all() == []
    action = replies[0]["interactive"]["action"]
    ids = [row["id"] for section in action["sections"] for row in section["rows"]]
    assert f"{render.ADDR}:{render.ADDR_PICK}:0" in ids
    assert f"{render.ADDR}:{render.ADDR_PICK}:{render.ADDR_RAW}" not in ids

    await navigation.AddressNavigation(db).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_PICK}:0"
    )

    order = (await db.execute(select(Order))).scalars().one()
    assert order.delivery_address_text == HOME
    assert order.delivery_lat == 17.4239
    assert len(await AddressBook(db).saved(restaurant.id, DINER)) == 1


async def test_a_chosen_saved_address_in_the_flow_places_the_order(
    db, restaurant, menu
):
    home = await AddressBook(db).remember(restaurant.id, DINER, HOME)
    token = await _flow_cart(db, restaurant, menu)

    await navigation.CartFlow(db).submitted(
        restaurant, DINER, {"flow_token": token, "q1": "1", "choice": str(home.id)}
    )

    order = (await db.execute(select(Order))).scalars().one()
    assert order.diner_address_id == home.id


async def test_declining_to_save_still_delivers_but_remembers_nothing(
    db, restaurant, menu, monkeypatch
):
    """A one-off delivery to somebody else's house."""
    _fake_google(monkeypatch)
    token = await _flow_cart(db, restaurant, menu)

    await navigation.CartFlow(db).submitted(
        restaurant,
        DINER,
        {"flow_token": token, "q1": "1", "new_address": OFFICE, "save": False},
    )
    await navigation.AddressNavigation(db).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_PICK}:0"
    )

    order = (await db.execute(select(Order))).scalars().one()
    assert order.delivery_address_text == OFFICE
    # Snapshotted onto the order, absent from the book, and pointing at nothing.
    assert order.diner_address_id is None
    assert await AddressBook(db).saved(restaurant.id, DINER) == []


async def test_an_empty_address_falls_back_to_asking_in_the_chat(
    db, restaurant, menu
):
    """The form closed with nothing in it. The cart survives and we ask."""
    token = await _flow_cart(db, restaurant, menu)

    replies = await navigation.CartFlow(db).submitted(
        restaurant, DINER, {"flow_token": token, "q1": "1", "new_address": ""}
    )

    assert (await db.execute(select(Order))).scalars().all() == []
    assert "deliver" in str(replies).lower()
    assert await navigation.awaiting_address(db, restaurant.id, DINER) is True
    # And the quantities they set were still applied — the cart is not lost.
    cart = await CartService(db).get_cart(restaurant.id, DINER)
    assert cart is not None and cart.items


async def test_a_flow_cannot_deliver_to_another_diners_saved_address(
    db, restaurant, menu
):
    """The submitted `choice` is a claim, exactly like a submitted quantity."""
    theirs = await AddressBook(db).remember(restaurant.id, STRANGER, OFFICE)
    token = await _flow_cart(db, restaurant, menu)

    await navigation.CartFlow(db).submitted(
        restaurant, DINER, {"flow_token": token, "q1": "1", "choice": str(theirs.id)}
    )

    assert (await db.execute(select(Order))).scalars().all() == []


async def test_a_replayed_submission_orders_once(db, restaurant, menu, monkeypatch):
    """The flow token is single-use, and that is what makes it so."""
    _fake_google(monkeypatch)
    token = await _flow_cart(db, restaurant, menu)
    body = {"flow_token": token, "q1": "1", "new_address": HOME}

    await navigation.CartFlow(db).submitted(restaurant, DINER, body)
    await navigation.AddressNavigation(db).handle(
        restaurant, DINER, f"{render.ADDR}:{render.ADDR_PICK}:0"
    )
    # Replayed: the token was cleared on the first call, win or lose, so this
    # is rejected before the address is even looked at again.
    await navigation.CartFlow(db).submitted(restaurant, DINER, dict(body))

    assert len((await db.execute(select(Order))).scalars().all()) == 1
