"""The dine-in order form: the menu with photographs, and the round it places.

⚠️ **WHAT THESE PIN FIRST IS THE JSON, BECAUSE META VALIDATES IT AND WE CANNOT.**
`tests/cart/test_order_flow.py` says it in those words: a bad flow is "not a
lint failure or a type error — it is a 200 response with `validation_errors` in
the body". This file asserts the shape of every construct §191 relies on, so a
refusal shows up here rather than as a diner staring at a form that will not
open.

⚠️ **AND THE SECOND THING IS THAT THE ORDER IS PLACED BY THE GUARDED PATH.** The
CART footer is `complete`, not `data_exchange`, so the round goes through the
same `nfm_reply` route as every other order — the one carrying the
duplicate-order guards. A flow that placed orders from inside an endpoint
exchange would have a second placement path reachable by a redelivered request.
"""

from __future__ import annotations

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest

from app.cart.service import CartService
from app.chat import table_flow
from app.core import storage
from app.models.order import FulfilmentMode
from app.models.table import RestaurantTable

from tests.cart.conftest import DINER

pytestmark = pytest.mark.asyncio

#: A number that HAS a Flow encryption key registered. §231 declines every
#: endpoint-backed flow without one, because Meta encrypts the exchange with
#: whatever key the sending number holds and nothing can read it otherwise.
_KEYED = datetime(2026, 10, 1, tzinfo=UTC)

ALICE = DINER
BOB = "919000000088"


def _screen(name: str) -> dict:
    return next(s for s in table_flow.flow_json()["screens"] if s["id"] == name)


def _find(children: list, kind: str) -> dict | None:
    for child in children:
        if child.get("type") == kind:
            return child
        nested = child.get("children")
        if nested:
            found = _find(nested, kind)
            if found is not None:
                return found
    return None


# ----------------------------------------------------------------- the JSON


async def test_the_flow_declares_three_screens_and_an_endpoint():
    """⚠️ **TWO SCREENS BECAME THREE IN §221.** `SECTIONS` then `ITEMS`,
    mirroring `order_flow_v3` — because the flat screen it replaces carried a
    cap on the WHOLE menu, and an ordinary full dine-in menu tripped it."""
    flow = table_flow.flow_json()

    assert [s["id"] for s in flow["screens"]] == ["SECTIONS", "ITEMS", "CART"]
    assert flow["version"] == table_flow.FLOW_VERSION
    # Endpoint-backed, because the cart is shared: what this diner sees has to
    # include what their friends just added.
    assert flow["data_api_version"] == "3.0"


async def test_no_screen_navigates_anywhere():
    """⚠️ **THE CONSTRAINT THAT SHAPED THIS FLOW.** Meta refuses same-screen
    navigation (`INVALID_NAVIGATE_ACTION_NEXT_SCREEN_NAME`) and refuses an
    `INIT` naming a screen with incoming edges (§119). Both are avoided by
    having no static `navigate` action at all — the endpoint names every next
    screen."""
    flow = table_flow.flow_json()

    rendered = str(flow)
    assert '"navigate"' not in rendered, "the endpoint does the routing"


async def test_the_routing_model_connects_every_screen():
    """⚠️ **THIS TEST PINNED THE BUG IT NOW GUARDS.** It asserted
    `{MENU: [], CART: []}`, because the flow believed a `data_exchange`
    transition needed no declared edge. Meta refused the upload:

        INVALID_ROUTING_MODEL — "Following screens are not connected with the
        rest of the screens: [CART]. All screens should be connected."

    `routing_model` is the screen GRAPH, not a list of `navigate` actions. The
    proof was already in the repository: `order_flow_v2` declares
    `{ADDRESS: [CONFIRM], CONFIRM: []}` for two screens joined by
    `data_exchange`, and it is PUBLISHED. This is `test_order_flow_v2.py`'s
    `test_the_routing_model_covers_every_screen_that_is_navigated_to`, which
    this flow should have had from the start.
    """
    declared = table_flow.flow_json()["routing_model"]

    assert set(declared) == {table_flow.SECTIONS, table_flow.ITEMS, table_flow.CART}
    assert declared[table_flow.SECTIONS] == [table_flow.ITEMS]
    assert declared[table_flow.ITEMS] == [table_flow.CART]
    assert declared[table_flow.CART] == [], "nothing follows the terminal screen"

    # Every screen reachable, and the entry screen a root — §119. Meta checks
    # both, and names neither until upload.
    reachable = {t for targets in declared.values() for t in targets}
    assert set(declared) - reachable == {table_flow.SECTIONS}, (
        "SECTIONS must be the only screen with no incoming edge"
    )
    ids = {s["id"] for s in table_flow.flow_json()["screens"]}
    assert ids == set(declared), "a screen Meta renders but the graph omits"


async def test_the_sections_screen_is_a_required_radio_over_dynamic_data():
    """⚠️ **A RADIO, AND `required` UNLIKE THE DISH PICKER (§221).** Every
    kitchen that can open this form has at least one section — `offer` checks —
    so the question is constant across tenants and Meta can hold the diner to
    it. There is also no screen to answer an empty submission with: SECTIONS is
    the root, and §119 forbids an edge back into it.
    """
    sections = _screen("SECTIONS")
    group = _find(sections["layout"]["children"], "RadioButtonsGroup")

    assert group is not None
    assert group["data-source"] == "${data.sections}"
    assert group["required"] is True
    assert sections["data"]["sections"]["type"] == "array"
    assert sections["terminal"] is False
    # ⚠️ NO `NavigationList`. `order_flow_v3` states the ground: this codebase
    # does not build on Flow constructs it has not proven.
    assert "NavigationList" not in str(sections)


async def test_the_items_screen_is_one_checkbox_group_over_dynamic_data():
    """One component for one section's dishes, not `menu_picker`'s eight fixed
    dropdowns — so the number of categories stops being a property of the
    published JSON."""
    items = _screen("ITEMS")
    group = _find(items["layout"]["children"], "CheckboxGroup")

    assert group is not None
    assert group["data-source"] == "${data.dishes}"
    assert items["data"]["dishes"]["type"] == "array"
    # The picker's own image property — Flow JSON 5.0. Declared in the schema
    # so a dish can carry one.
    assert "image" in items["data"]["dishes"]["items"]["properties"]
    assert items["terminal"] is False
    # ⚠️ NEVER `required`: a diner who opened a section and changed their mind
    # still has to reach the cart — the round may hold somebody else's picks.
    assert group["required"] is False


async def test_no_component_property_is_an_empty_string():
    """⚠️ FLOW JSON 6.0 REFUSES ONE, and the refusal arrives as
    `validation_errors` in a 200. `menu_picker` and `flow.py` both carry an
    `EMPTY` sentinel for exactly this; so does this flow."""

    def walk(node):
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(value, str):
                    assert value != "", f"empty string at {key}"
                else:
                    walk(value)
        elif isinstance(node, list):
            for item in node:
                walk(item)

    walk(table_flow.flow_json())


async def test_the_items_example_image_is_a_real_decodable_jpeg():
    """⚠️ **THE EXAMPLE CARRIES A GENUINE IMAGE, AND THAT IS THE POINT.** This
    test used to assert the opposite — that `__example__` omits `image`, because
    "a one-character placeholder is not a decodable image and Flow JSON 6.0
    refuses an empty string". Both true; the conclusion missed the third option.
    A small VALID JPEG is what makes Meta's Builder preview render the menu as a
    diner sees it, instead of a list of bare titles that looks exactly like
    images being broken.

    So this asserts what Meta will actually try to do with the string: decode it.
    A literal mangled by a line break would otherwise pass any length or prefix
    check and fail silently in the Builder.
    """
    import base64
    import io

    from PIL import Image

    dishes = _screen("ITEMS")["data"]["dishes"]
    examples = dishes["__example__"]

    assert examples, "the menu example must show at least one dish"
    for option in examples:
        encoded = option["image"]
        assert not encoded.startswith("data:"), (
            "list-component images want the bare payload, no data: URI — "
            "storage.thumbnail_b64 says so and produces the same shape"
        )
        raw = base64.b64decode(encoded, validate=True)
        with Image.open(io.BytesIO(raw)) as image:
            image.load()
            assert image.format == "JPEG"

        # Meta's cap for Checkbox Group / Radio Buttons Group / Dropdown, which
        # `storage.THUMB_MAX_B64_BYTES` is sized against. An example that broke
        # it would refuse the whole flow.
        assert len(encoded) <= storage.THUMB_MAX_B64_BYTES


async def test_the_cart_footer_completes_rather_than_exchanging():
    """⚠️ **THE WHOLE GUARD.** `complete` sends the submission down the
    `nfm_reply` path, "which already carries every duplicate-order guard" —
    v2's confirm footer makes the same call for the same reason. Placing from
    inside an exchange would be a second placement route with none of them."""
    cart = _screen("CART")
    footer = _find(cart["layout"]["children"], "Footer")

    assert footer["on-click-action"]["name"] == "complete"
    assert cart["terminal"] is True
    # And the button names the amount, because a button that takes money must
    # say what it will charge.
    assert footer["label"] == "${data.pay_label}"


async def test_the_picker_footers_exchange_rather_than_completing():
    """The other half, now twice: SECTIONS hands its choice to the endpoint,
    which answers with that section's dishes; ITEMS hands its picks, which go
    into the shared cart and answer with CART."""
    sections_footer = _find(_screen("SECTIONS")["layout"]["children"], "Footer")
    items_footer = _find(_screen("ITEMS")["layout"]["children"], "Footer")

    assert sections_footer["on-click-action"]["name"] == "data_exchange"
    assert sections_footer["on-click-action"]["payload"] == {
        "section": "${form.section}"
    }
    assert items_footer["on-click-action"]["name"] == "data_exchange"
    assert items_footer["on-click-action"]["payload"] == {"picked": "${form.picked}"}


# ------------------------------------------------------------- the screen data


async def test_the_items_data_carries_a_photo_per_dish(db, restaurant, menu):
    menu["chicken_biryani"].image_thumb_b64 = "QUJD"
    await db.commit()
    section_id = menu["chicken_biryani"].category_id
    dishes = await table_flow.dishes_in(db, restaurant.id, section_id)

    data = table_flow.items_data("Biryani", dishes)

    assert data["heading"] == "Biryani"
    by_title = {o["title"]: o for o in data["dishes"]}
    assert by_title["Chicken Biryani"]["image"] == "QUJD"
    assert by_title["Chicken Biryani"]["description"] == "₹320"
    # ⚠️ A DISH WITHOUT A PHOTO CARRIES NO `image` KEY AT ALL, rather than an
    # empty string — which 6.0 refuses and which would take the whole menu down
    # with it. (Butter Naan is in another section; see the next test.)


async def test_a_dish_with_no_photo_still_appears(db, restaurant, menu):
    """A menu row without a picture still sells food. Dropping it would hide
    half a kitchen's menu for want of a photographer."""
    section_id = menu["butter_naan"].category_id
    dishes = await table_flow.dishes_in(db, restaurant.id, section_id)

    rows = table_flow.items_data("Breads", dishes)["dishes"]

    titles = [o["title"] for o in rows]
    assert "Butter Naan" in titles
    assert all("image" not in o for o in rows if o["title"] == "Butter Naan")


async def test_the_sections_data_names_the_table_and_counts_the_dishes(
    db, restaurant, menu
):
    """⚠️ **THE HEADING NAMES THE TABLE, WHICH IS THE ONE THING v3's SECTIONS
    SCREEN DOES NOT SAY.** A diner who scanned a sticker needs to see the form
    knows which table they are at before adding to a bill somebody else is also
    adding to.
    """
    sections = await table_flow.sections_for(db, restaurant.id)

    data = table_flow.sections_data(restaurant, "Table 7", sections)

    assert data["heading"].endswith("Table 7")
    assert data["sections"], "a menu with no sections is not a menu"
    # The count is what makes a section worth tapping into rather than a guess.
    assert all(
        row["description"].endswith("dish") or row["description"].endswith("dishes")
        for row in data["sections"]
    )
    assert "1 dish" in [row["description"] for row in data["sections"]] or all(
        row["description"] != "1 dishes" for row in data["sections"]
    ), "one dish is singular"


async def test_the_cart_data_names_who_ordered_what(db, restaurant, menu):
    carts = CartService(db)
    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 2)
    cart = await carts.get_cart(restaurant.id, ALICE)
    totals = await carts.calculate_totals(cart, restaurant.id)
    lines = [
        SimpleNamespace(
            name="Chicken Biryani",
            quantity=2,
            unit_price_paise=32000,
            cart_item_id=cart.items[0].id,
            added_by_wa_id=ALICE,
        )
    ]

    data, slots = table_flow.cart_data(
        "Table 7", lines, totals, {ALICE: "Alice"},
        # ⚠️ **PASSED SINCE §230, AND IT USED TO COME FROM A SETTING.** The
        # per-round label is what a kitchen that charges each round shows, and
        # that is now a column rather than a deployment switch — so the branch
        # has to be chosen here rather than inherited from a test-env default.
        running_tab=False,
    )

    assert "Chicken Biryani · Alice" in data["l1_label"]
    assert data["l1_qty"] == "2"
    assert data["l1_visible"] is True
    assert data["l2_visible"] is False
    assert data["l2_label"] == table_flow.EMPTY, "never an empty string"
    assert slots == {"q1": cart.items[0].id}
    assert data["pay_label"].startswith("Pay ₹"), (
        "a kitchen charging per round promises a payment"
    )


async def test_the_pay_label_tells_the_truth_on_a_running_tab(
    db, restaurant, menu
):
    """⚠️ **THE OTHER HALF, WHICH NOTHING PINNED (§230).** §205's note says the
    wording "has to be honest in both worlds", and only the per-round world was
    asserted — while the deployment setting it keyed on defaulted false in the
    test environment and true in production. So the label every real diner saw
    was the one no test covered.
    """
    carts = CartService(db)
    await carts.add_item(restaurant.id, ALICE, menu["chicken_biryani"].id, 1)
    cart = await carts.get_cart(restaurant.id, ALICE)
    totals = await carts.calculate_totals(cart, restaurant.id)
    lines = [
        SimpleNamespace(
            name="Chicken Biryani",
            quantity=1,
            unit_price_paise=32000,
            cart_item_id=cart.items[0].id,
            added_by_wa_id=ALICE,
        )
    ]

    data, _ = table_flow.cart_data(
        "Table 7", lines, totals, {ALICE: "Alice"}, running_tab=True,
    )

    assert data["pay_label"].startswith("Send to the kitchen"), (
        "on a tab the round is sent, not paid for — the money comes at settle"
    )
    assert "Pay" not in data["pay_label"], "it must promise no payment page"


# ------------------------------------------------------------------ the offer


@pytest.fixture
async def seated(db, restaurant, monkeypatch):
    """A restaurant with dine-in on, one table, and Alice sitting at it."""
    from app.core.config import settings
    from app.dine_in import sittings

    monkeypatch.setattr(settings, "ordering_table_flow_enabled", True)
    restaurant.dine_in_enabled = True
    row = RestaurantTable(restaurant_id=restaurant.id, code="TBLK7M2P", label="7")
    db.add(row)
    await db.commit()
    await db.refresh(row)
    await sittings.open_at(db, row, ALICE, display_name="Alice")
    return row


# ⚠️ **`test_the_pilot_list_does_not_gate_dine_in` LIVED HERE UNTIL §227.** It
# pinned that `table_flow.enabled` ignores `ordering_pilot_restaurant_ids`, which
# §223 had just stopped reading. §227 deleted the setting outright — every
# restaurant gets every feature — so there is no longer a list to be ignored and
# the assertion cannot be written. The history is README §223; the half that
# survives is the deployment switch below.


async def test_the_deployment_switch_still_refuses(
    db, restaurant, menu, seated, monkeypatch
):
    """The gate that remains. Dropping the pilot list must not drop both."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "ordering_table_flow_enabled", False)
    account = SimpleNamespace(
        table_flow_id="flow-1", restaurant_id=restaurant.id,
        flow_key_uploaded_at=_KEYED,  # §231: a number with no key cannot decrypt
    )

    assert table_flow.enabled(restaurant.id) is False
    assert await table_flow.offer(db, account, restaurant, ALICE, "7") is None


async def test_the_offer_falls_back_when_nothing_is_provisioned(
    db, restaurant, menu, seated
):
    """⚠️ EVERY FALLBACK IS A LOGGED REASON, not a silent None — §68's rule.
    An account with no `table_flow_id` has no form to send, and the chat path
    §190 shipped is the tested surface underneath."""
    account = SimpleNamespace(table_flow_id=None)

    assert await table_flow.offer(db, account, restaurant, ALICE, "7") is None


async def test_a_big_menu_now_gets_the_form_instead_of_the_chat_path(
    db, restaurant, menu, seated, monkeypatch
):
    """⚠️ **THE REFUSAL THIS REPLACES WAS THE WHOLE REASON FOR §221.**

    `offer` used to count every available dish and return None past
    `MAX_DISHES = 40` — "refused, not truncated", which was the right rule
    applied to the wrong unit. An ordinary full dine-in menu has more than 40
    dishes, so the commonest real tenant silently got the conversational path
    and nothing looked broken.

    The cap now bounds ONE SECTION, inside `dishes_in`, so a large menu opens
    the form and only the tail of an unusually long category is lost. This
    squeezes the per-section cap to 1 to prove the form still sends.
    """
    monkeypatch.setattr(table_flow, "MAX_DISHES_PER_SECTION", 1)
    account = SimpleNamespace(
        table_flow_id="flow-1", restaurant_id=restaurant.id,
        flow_key_uploaded_at=_KEYED,  # §231: a number with no key cannot decrypt
    )

    sent = await table_flow.offer(db, account, restaurant, ALICE, "7")

    assert sent is not None, "a big menu must still get the form"


async def test_the_offer_falls_back_when_nothing_is_available(
    db, restaurant, menu, seated, monkeypatch
):
    """⚠️ **STILL A LOGGED FALLBACK, JUST ON A DIFFERENT QUESTION.** A
    `data-source` bound to an empty array behind a visible component is one of
    §44's refusals, so a kitchen with no section that has an available dish has
    nothing to put on the SECTIONS screen."""
    async def nothing(db_, restaurant_id):
        return []

    monkeypatch.setattr(table_flow, "sections_for", nothing)
    account = SimpleNamespace(
        table_flow_id="flow-1", restaurant_id=restaurant.id,
        flow_key_uploaded_at=_KEYED,  # §231: a number with no key cannot decrypt
    )

    assert await table_flow.offer(db, account, restaurant, ALICE, "7") is None


async def test_the_offer_sends_a_live_draft_form(db, restaurant, menu, seated):
    account = SimpleNamespace(
        table_flow_id="flow-1", flow_key_uploaded_at=_KEYED,  # §231
    )

    sent = await table_flow.offer(db, account, restaurant, ALICE, "7")

    assert sent is not None
    action = sent["interactive"]["action"]["parameters"]
    assert action["flow_id"] == "flow-1"
    assert action["flow_action"] == "data_exchange"
    # ⚠️ DRAFT UNTIL SOMEBODY HAS WALKED IT ON A HANDSET (§103), and the flag
    # that lifts it is separate from the one that enables the feature.
    assert action["mode"] == "draft"
    assert "Table" in sent["interactive"]["body"]["text"] or "7" in str(sent)


# ------------------------------------------------------- the two exchanges


async def _only_order(db):
    """The one order, with its lines eagerly loaded.

    ⚠️ `selectinload`, because a lazy load on `order.items` here is a
    `MissingGreenlet` — the same trap `CartService.get_cart` documents for its
    own eager load, met from the test side.
    """
    from sqlalchemy import select
    from sqlalchemy.orm import selectinload

    from app.models.order import Order

    return (
        await db.execute(select(Order).options(selectinload(Order.items)))
    ).scalars().one()


def _request(action: str, screen: str | None, data: dict):
    """One decrypted call, in `flow_crypto.Request`'s shape."""
    from app.chat.flow_crypto import Request

    return Request(
        action=action,
        screen=screen,
        data=data,
        flow_token="tok",
        version="3.0",
        aes_key=b"0" * 16,
        iv=b"0" * 16,
    )


@pytest.fixture
async def opened(db, restaurant, menu, seated):
    """Alice has the form open, with its slot recorded."""
    account = SimpleNamespace(
        table_flow_id="flow-1", restaurant_id=restaurant.id,
        flow_key_uploaded_at=_KEYED,  # §231: a number with no key cannot decrypt
    )
    await table_flow.offer(db, account, restaurant, ALICE, "7")
    from app.chat.navigation import _session

    return account, await _session(db, restaurant.id, ALICE)


async def _pick(db, account, session, dish, picks: list[str]) -> dict:
    """Walk SECTIONS then ITEMS, which is what a diner does since §221.

    ⚠️ **THE SECTION COMES FROM THE DISH, NOT FROM A LITERAL.** A test that
    hard-coded a category id would pass against the wrong section's dishes the
    day the fixture's order changed, and the thing under test is that `dishes_in`
    scopes by both restaurant AND category.
    """
    await table_flow.exchange(
        db,
        account,
        session,
        _request("data_exchange", "SECTIONS", {"section": str(dish.category_id)}),
    )
    return await table_flow.exchange(
        db, account, session, _request("data_exchange", "ITEMS", {"picked": picks})
    )


async def test_init_opens_on_the_sections(db, restaurant, menu, opened):
    """⚠️ **THE ROOT IS SECTIONS SINCE §221**, and the heading still names the
    table — a diner who scanned a sticker has to see the form knows which one
    before they add to a shared bill."""
    account, session = opened

    answer = await table_flow.exchange(
        db, account, session, _request("INIT", None, {})
    )

    assert answer["screen"] == "SECTIONS"
    assert answer["data"]["sections"], "a menu with no sections is not a menu"
    assert "Table 7" in answer["data"]["heading"] or "7" in answer["data"]["heading"]


async def test_picking_a_section_answers_with_only_that_sections_dishes(
    db, restaurant, menu, opened
):
    """The drill-down, and the reason the whole-menu cap could go.

    ⚠️ **A SECOND CATEGORY IS MADE HERE**, because the shared `menu` fixture
    puts every dish in one ("Mains") — against that fixture alone a screen
    carrying the whole menu and a screen carrying one section are
    indistinguishable, which is the thing under test.
    """
    from app.models.menu import MenuCategory

    breads = MenuCategory(
        restaurant_id=restaurant.id, slug="breads", title="Breads", sort_order=2
    )
    db.add(breads)
    await db.commit()
    await db.refresh(breads)
    menu["butter_naan"].category_id = breads.id
    await db.commit()

    account, session = opened

    answer = await table_flow.exchange(
        db,
        account,
        session,
        _request(
            "data_exchange",
            "SECTIONS",
            {"section": str(menu["chicken_biryani"].category_id)},
        ),
    )

    assert answer["screen"] == "ITEMS"
    titles = [row["title"] for row in answer["data"]["dishes"]]
    assert "Chicken Biryani" in titles
    # Moved to Breads, so this screen must not carry it.
    assert "Butter Naan" not in titles

    # And the other way round, so the filter is not just an ordering accident.
    other = await table_flow.exchange(
        db, account, session, _request("data_exchange", "SECTIONS", {"section": str(breads.id)})
    )
    assert [row["title"] for row in other["data"]["dishes"]] == ["Butter Naan"]


async def test_an_unreadable_section_reopens_the_sections(
    db, restaurant, menu, opened
):
    """⚠️ NOT AN ERROR SCREEN. `required: True` means Meta should never send
    this, so an unreadable id is a replayed request or a definition that moved
    on — and re-opening the root is both recoverable and always true."""
    account, session = opened

    answer = await table_flow.exchange(
        db, account, session, _request("data_exchange", "SECTIONS", {"section": "x"})
    )

    assert answer["screen"] == "SECTIONS"


async def test_another_tenants_section_shows_nothing_of_theirs(
    db, restaurant, menu, opened
):
    """⚠️ **THE ID ARRIVES IN A FORM SUBMISSION.** A category belonging to
    somebody else must answer with no dishes rather than with their menu —
    `section_dishes` scopes by restaurant as well as by category, and this is
    that rule at the flow's own boundary."""
    from app.models.menu import MenuCategory
    from app.models.restaurant import Restaurant

    other = Restaurant(name="Elsewhere", slug="elsewhere")
    db.add(other)
    await db.commit()
    await db.refresh(other)
    theirs = MenuCategory(
        restaurant_id=other.id, slug="theirs", title="Theirs", sort_order=1
    )
    db.add(theirs)
    await db.commit()
    await db.refresh(theirs)

    account, session = opened
    answer = await table_flow.exchange(
        db,
        account,
        session,
        _request("data_exchange", "SECTIONS", {"section": str(theirs.id)}),
    )

    # Nothing available in it for THIS restaurant, so back to the root.
    assert answer["screen"] == "SECTIONS"


async def test_picking_dishes_fills_the_tables_cart_and_answers_with_it(
    db, restaurant, menu, opened
):
    """⚠️ **QUANTITY ONE, AND THE REVIEW SCREEN IS WHERE IT CHANGES.** A
    checkbox says "I want this", not "how many" — asking both on one control is
    the overloaded screen Meta's own guidance warns against."""
    account, session = opened
    picks = [str(menu["chicken_biryani"].id), str(menu["butter_naan"].id)]

    # ⚠️ BOTH DISHES, THOUGH ONE IS IN ANOTHER SECTION. `ITEMS` only SHOWS one
    # section's dishes; the endpoint adds whatever ids it is handed, so a
    # submission naming a dish from elsewhere on the same menu still lands.
    # That is what makes a round buildable across sections at all.
    answer = await _pick(db, account, session, menu["chicken_biryani"], picks)

    assert answer["screen"] == "CART"
    cart = await CartService(db).get_cart(restaurant.id, ALICE)
    # ⚠️ THE TABLE'S CART, not Alice's own — the whole point of dine-in.
    assert cart.table_sitting_id is not None
    assert cart.fulfilment_mode is FulfilmentMode.dine_in
    assert {line.quantity for line in cart.items} == {1}
    assert len(cart.items) == 2
    # The labels name her, because the cart is shared.
    assert " · Alice" in answer["data"]["l1_label"]


async def test_a_dish_that_cannot_be_added_does_not_lose_the_round(
    db, restaurant, menu, opened
):
    """One sold-out dish must not take the other two with it. The review
    screen is the diner's own check on what landed."""
    account, session = opened
    menu["butter_naan"].available = False
    await db.commit()
    picks = [str(menu["chicken_biryani"].id), str(menu["butter_naan"].id)]

    answer = await _pick(db, account, session, menu["chicken_biryani"], picks)

    assert answer["screen"] == "CART"
    cart = await CartService(db).get_cart(restaurant.id, ALICE)
    assert [line.menu_item_id for line in cart.items] == [
        menu["chicken_biryani"].id
    ]


async def test_rubbish_in_the_picks_is_ignored(db, restaurant, menu, opened):
    """A submitted id is diner-supplied by the time it returns through Meta."""
    account, session = opened

    answer = await _pick(
        db, account, session, menu["chicken_biryani"], ["not-a-number", "999999"]
    )

    assert answer["screen"] == "CART"


async def test_two_diners_pick_into_one_cart(db, restaurant, menu, seated):
    """The feature, through the form: two phones, two picks, one bill."""
    from app.dine_in import sittings

    table = seated
    await sittings.open_at(db, table, BOB, display_name="Bob")
    account = SimpleNamespace(
        table_flow_id="flow-1", restaurant_id=restaurant.id,
        flow_key_uploaded_at=_KEYED,  # §231: a number with no key cannot decrypt
    )
    from app.chat.navigation import _session

    for diner, dish in ((ALICE, "chicken_biryani"), (BOB, "butter_naan")):
        await table_flow.offer(db, account, restaurant, diner, "7")
        session = await _session(db, restaurant.id, diner)
        await _pick(db, account, session, menu[dish], [str(menu[dish].id)])

    cart = await CartService(db).get_cart(restaurant.id, ALICE)
    assert {line.added_by_wa_id for line in cart.items} == {ALICE, BOB}
    assert len(cart.items) == 2


# ------------------------------------------------------------ the submission


async def test_the_submission_sets_quantities_and_places_the_round(
    db, restaurant, menu, opened
):
    account, session = opened
    await table_flow.exchange(
        db, account, session,
        _request("data_exchange", "ITEMS", {"picked": [str(menu["chicken_biryani"].id)]}),
    )

    replies = await table_flow.submitted(
        db, restaurant, ALICE, {"q1": "3"}, session
    )

    assert replies, "the diner is told what happened"
    order = await _only_order(db)
    assert order.fulfilment_mode is FulfilmentMode.dine_in
    assert order.table_sitting_id is not None
    assert [(i.name, i.qty) for i in order.items] == [("Chicken Biryani", 3)]
    assert order.items[0].ordered_by_name == "Alice"


async def test_zero_removes_a_line(db, restaurant, menu, opened):
    """⚠️ THE ONLY WAY THIS FORM TAKES SOMETHING OFF THE ORDER. A dropdown that
    offers 0 and then ignores it is a diner being told their tap did not
    register."""
    account, session = opened
    picks = [str(menu["chicken_biryani"].id), str(menu["butter_naan"].id)]
    await table_flow.exchange(
        db, account, session, _request("data_exchange", "ITEMS", {"picked": picks})
    )

    await table_flow.submitted(db, restaurant, ALICE, {"q1": "0", "q2": "2"}, session)

    order = await _only_order(db)
    assert [(i.name, i.qty) for i in order.items] == [("Butter Naan", 2)]


async def test_everything_zeroed_places_nothing(db, restaurant, menu, opened):
    """Saying so beats placing an empty order or failing silently."""
    account, session = opened
    await table_flow.exchange(
        db, account, session,
        _request("data_exchange", "ITEMS", {"picked": [str(menu["coke"].id)]}),
    )

    replies = await table_flow.submitted(db, restaurant, ALICE, {"q1": "0"}, session)

    from sqlalchemy import select

    from app.models.order import Order

    assert (await db.execute(select(Order))).scalars().all() == []
    assert replies


async def test_a_replayed_submission_places_nothing_twice(
    db, restaurant, menu, opened
):
    """⚠️ **THE TOKEN IS CLEARED BEFORE ANYTHING IS PLACED**, which is what
    stops a redelivered submission ordering twice. On a shared cart it matters
    more than anywhere else: a double placement would charge one diner for a
    round their friends are still adding to."""
    account, session = opened
    await table_flow.exchange(
        db, account, session,
        _request("data_exchange", "ITEMS", {"picked": [str(menu["chicken_biryani"].id)]}),
    )

    await table_flow.submitted(db, restaurant, ALICE, {"q1": "1"}, session)
    await table_flow.submitted(db, restaurant, ALICE, {"q1": "1"}, session)

    from sqlalchemy import select

    from app.models.order import Order

    assert len((await db.execute(select(Order))).scalars().all()) == 1


# ------------------------------------------- publish status, per tenant (§226)


async def test_an_unpublished_deployment_stamps_mode_draft(
    db, restaurant, menu, seated, monkeypatch
):
    """`mode: draft` on the one path that still reaches a send.

    ⚠️ **THIS TEST USED A RECORDED DRAFT UNTIL §228, WHICH NOW DECLINES.** §226
    pinned that a flow recorded as DRAFT is SENT with `mode: draft`, because the
    deployment-wide flag was getting it wrong for new tenants. §228 went
    further: a draft renders for nobody whatever mode it carries, so `offer`
    refuses and the chat path runs — see `test_draft_flows_decline.py`.

    What is left for the flag to answer is the UNRECORDED case, which is every
    account that predates `flow_status`. A deployment that has not published
    stamps the mode; one that has does not.
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "ordering_table_flow_published", False)
    account = SimpleNamespace(
        table_flow_id="flow-1", restaurant_id=restaurant.id, flow_status=None,
        # ⚠️ **§231 REQUIRES A REGISTERED FLOW KEY TO SEND.** A number
        # holding none cannot have a data-exchange payload decrypted, so
        # `offer` declines rather than sending a form nobody can open. A
        # real `WhatsAppAccount` always has the column; a SimpleNamespace
        # has to say so.
        flow_key_uploaded_at=_KEYED,
    )

    sent = await table_flow.offer(db, account, restaurant, ALICE, "7")

    assert sent is not None, "an unrecorded flow is still sent"
    assert sent["interactive"]["action"]["parameters"]["mode"] == "draft"


async def test_a_published_flow_is_not_sent_as_a_draft(
    db, restaurant, menu, seated, monkeypatch
):
    """⚠️ THE SILENT HALF OF THE PAIR. `mode: draft` on a live flow delivers to
    nobody but numbers holding a role on the Meta app — an accepted response, a
    message id, and nothing on the phone, which is how 2026-08-29 was spent."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "ordering_table_flow_published", False)
    account = SimpleNamespace(
        table_flow_id="flow-1",
        restaurant_id=restaurant.id,
        flow_status={"table_flow_id": "PUBLISHED"},
        # ⚠️ **§231 REQUIRES A REGISTERED FLOW KEY TO SEND.** A number
        # holding none cannot have a data-exchange payload decrypted, so
        # `offer` declines rather than sending a form nobody can open. A
        # real `WhatsAppAccount` always has the column; a SimpleNamespace
        # has to say so.
        flow_key_uploaded_at=_KEYED,
    )

    sent = await table_flow.offer(db, account, restaurant, ALICE, "7")

    assert "mode" not in sent["interactive"]["action"]["parameters"]


async def test_an_unrecorded_tenant_still_follows_the_deployment_flag(
    db, restaurant, menu, seated, monkeypatch
):
    """⚠️ ADDITIVE, NOT A CUTOVER. Every existing account has an empty
    `flow_status`, so an unobserved flow must behave exactly as it did before —
    otherwise deploying this changes what the live tenant is sent."""
    from app.core.config import settings

    monkeypatch.setattr(settings, "ordering_table_flow_published", True)
    account = SimpleNamespace(
        table_flow_id="flow-1", restaurant_id=restaurant.id, flow_status=None,
        # ⚠️ **§231 REQUIRES A REGISTERED FLOW KEY TO SEND.** A number
        # holding none cannot have a data-exchange payload decrypted, so
        # `offer` declines rather than sending a form nobody can open. A
        # real `WhatsAppAccount` always has the column; a SimpleNamespace
        # has to say so.
        flow_key_uploaded_at=_KEYED,
    )

    sent = await table_flow.offer(db, account, restaurant, ALICE, "7")

    assert "mode" not in sent["interactive"]["action"]["parameters"]
