"""Chat requests must reach the same Flows as their interactive controls."""

from datetime import UTC, datetime
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.api import webhooks
from app.cart.pipeline import Effect
from app.cart.service import CartService
from app.channels.base import SendError
from app.chat import flow, navigation, render
from app.models.messaging import DinerSession
from app.models.order import Order, OrderStatus
from app.models.whatsapp import ChannelProvider, ConnectionStatus, WhatsAppAccount
from app.self_delivery import tracking
from tests.cart.conftest import DINER, OTHER_DINER
from tests.channels.test_webhooks import envelope


class Recorder:
    def __init__(self):
        self.sent = []
        self.refuse_flow = False

    async def send(self, payload):
        if self.refuse_flow and payload.get("interactive", {}).get("type") == "flow":
            raise SendError("flow unavailable")
        self.sent.append(payload)
        return f"wamid.OUT{len(self.sent)}"

    async def mark_read(self, message_id):
        pass


@pytest.fixture
async def chat(monkeypatch, sessions, db, restaurant):
    account = WhatsAppAccount(
        # ⚠️ **§231: AN ENDPOINT-BACKED FLOW NEEDS A REGISTERED KEY.** Meta
        # encrypts the exchange with whatever key the SENDING NUMBER holds,
        # so `offer` declines when there is none rather than sending a form
        # nobody can open.
        flow_key_uploaded_at=datetime(2026, 10, 1, tzinfo=UTC),
        restaurant_id=restaurant.id, provider=ChannelProvider.gupshup,
        status=ConnectionStatus.live, phone_number_id="flow-phone",
        cart_flow_id="cart-flow", tracking_flow_id="tracking-flow",
    )
    db.add(account)
    await db.commit()
    recorder = Recorder()

    async def channel(*args):
        return recorder

    async def consent(*args):
        return {"shares": False}

    async def no_pipeline(*args):
        pytest.fail("navigation should not reach the LLM")

    from app.taste import consent as taste_consent

    webhooks.routing.invalidate()
    monkeypatch.setattr(webhooks, "SessionLocal", sessions)
    monkeypatch.setattr(webhooks, "get_router", lambda: None)
    monkeypatch.setattr(webhooks, "handle_message", no_pipeline)
    monkeypatch.setattr(webhooks.registry, "provider_for", channel)
    monkeypatch.setattr(taste_consent, "status", consent)
    yield SimpleNamespace(account=account, recorder=recorder)
    webhooks.routing.invalidate()


async def send(text, *, button=None, wamid="wamid.FLOW"):
    body = envelope("flow-phone", text, wamid)
    message = body["entry"][0]["changes"][0]["value"]["messages"][0]
    message["from"] = DINER
    if button:
        message.update(type="interactive", interactive={
            "type": "button_reply", "button_reply": {"id": button, "title": text},
        })
    await webhooks.handle_inbound(body, ChannelProvider.gupshup)


@pytest.fixture
async def filled_cart(db, restaurant, menu):
    return await CartService(db).add_item(
        restaurant.id, DINER, menu["butter_naan"].id, 4,
    )


# ⚠️ THE CART SCREEN IS NO LONGER REACHED BY TAPPING OR TYPING.
# "View cart" and "Edit cart" used to open the cart Flow; PLACE ORDER is now
# the only control that opens a flow at all. `test_looking_at_the_cart_never_
# opens_a_flow` below pins the replacement.
# ⚠️ `flow.CART`, NOT `flow.ADDRESS`. The published static flow carries
# `routing_model: null`, so Meta infers the entry from the first screen and
# refuses any other — "Specified screen ADDRESS is not allowed as first screen
# of this flow. Allowed screen name is: CART." This test asserted ADDRESS and
# passed, because nothing here talks to Meta; the refusal only exists at the
# wire. See `tests/channels/test_flow_payload.py`.
@pytest.mark.parametrize("text,button,screen", [
    ("Checkout", render.CHECKOUT, flow.CART),
    ("Please add my delivery address", None, flow.CART),
    ("New address", f"{render.ADDR}:{render.ADDR_NEW}", flow.CART),
    ("place my order", None, flow.CART),
])
async def test_chat_opens_the_expected_flow(
    chat, filled_cart, db, restaurant, text, button, screen,
):
    await send(text, button=button)
    (reply,) = chat.recorder.sent
    parameters = reply["interactive"]["action"]["parameters"]
    assert parameters["flow_id"] == "cart-flow"
    assert parameters["flow_action_payload"]["screen"] == screen
    assert (await db.execute(select(Order))).scalars().all() == []
    if screen == flow.CART:
        data = parameters["flow_action_payload"]["data"]
        # `screens[0]`, the CART screen — which declares everything ADDRESS
        # renders as well, because a flow with no endpoint can only move data
        # forward through the navigate payload.
        declared = flow.flow_json()["screens"][0]["data"]
        # SUPERSET, not equality. The payload must supply everything the
        # screen DECLARES — that is the property that makes it render — and it
        # also carries the form's own `q1..q8` initial values, which are field
        # values rather than declarations.
        assert set(declared) <= set(data)
        # The CART screen carries quantities in `l{n}_qty`; `q{n}` is the
        # dropdown the diner fills in. `address_screen_data` is what forwarded
        # `q{n}` when the flow opened at ADDRESS — which it can no longer do.
        assert data["l1_qty"] == "4"


async def test_navigation_is_not_mistaken_for_a_typed_address(
    chat, filled_cart, db, restaurant,
):
    """Mid-checkout, "edit my cart" is navigation — never a street address."""
    await navigation.CartNavigation(db)._checkout(restaurant, DINER)
    await send("edit my cart")
    first = chat.recorder.sent[0]
    assert first["interactive"]["type"] == "button"
    assert "Your order" in first["interactive"]["body"]["text"]


@pytest.mark.parametrize("text,button", [
    ("edit my cart", None),
    ("Could you please edit my cart?", None),
    ("Edit cart", render.EDIT),
    ("show my cart", None),
])
async def test_looking_at_the_cart_never_opens_a_flow(
    chat, filled_cart, db, restaurant, text, button,
):
    """PLACE ORDER IS THE ONLY CONTROL THAT OPENS A FLOW.

    Being handed a form to fill in and submit is a reasonable price for
    checkout, where an address and a confirmation are genuinely needed. It is
    not a reasonable price for glancing at your own cart, and it was what
    every one of these phrasings used to cost.
    """
    await send(text, button=button)
    assert chat.recorder.sent, "the diner got nothing"
    assert all(
        m.get("interactive", {}).get("type") != "flow" for m in chat.recorder.sent
    )


@pytest.mark.parametrize("text,expected_stage", [
    ("add address", navigation.ADDRESS_STAGE), ("edit cart", "new"),
])
async def test_flow_send_refusal_has_a_usable_fallback(
    chat, filled_cart, db, restaurant, text, expected_stage,
):
    chat.recorder.refuse_flow = True
    await send(text)
    # Not a message COUNT — an order view now brings its add-items list with
    # it. What must hold is that the diner got something and none of it is the
    # flow that just refused to send.
    assert chat.recorder.sent, "the refusal left the diner with nothing"
    assert all(
        m.get("interactive", {}).get("type") != "flow" for m in chat.recorder.sent
    )
    session = (await db.execute(select(DinerSession).where(
        DinerSession.restaurant_id == restaurant.id, DinerSession.diner_wa_id == DINER,
    ))).scalar_one()
    assert session.stage == expected_stage
    assert session.pending_flow is None


async def test_redelivery_does_not_answer_twice(chat, filled_cart):
    """Same `wamid` twice — the second is a WhatsApp retry, not a diner."""
    await send("edit cart")
    once = len(chat.recorder.sent)
    await send("edit cart")
    assert len(chat.recorder.sent) == once


async def test_empty_cart_does_not_open_checkout(chat):
    await send("add address")
    assert "cart is empty" in chat.recorder.sent[0]["text"]["body"]


@pytest.mark.parametrize("effect", [Effect.needs_clarification, Effect.mutated])
async def test_cart_result_preserves_questions_and_shows_summary_for_changes(
    chat, filled_cart, monkeypatch, effect,
):
    async def pipeline(*args):
        return SimpleNamespace(
            intent="simple_cart_update", effect=effect, duplicate=False,
            reply="Which item did you mean?", cart=SimpleNamespace(items=[filled_cart]),
        )

    monkeypatch.setattr(webhooks, "handle_message", pipeline)
    await send("make it two")
    if effect is Effect.mutated:
        summary, *rest = chat.recorder.sent
        assert summary["interactive"]["type"] == "button"
        # "Add items" moved from a button that cost a turn to the list that
        # follows the summary. The offer survives; the round trip does not.
        assert rest and rest[0]["interactive"]["type"] == "list"
        assert "Add items" in str(rest[0])
    else:
        (reply,) = chat.recorder.sent
        assert reply["text"]["body"] == "Which item did you mean?"


async def make_order(db, restaurant_id, *, code="NDTEST1", diner=DINER):
    order = Order(
        restaurant_id=restaurant_id, diner_wa_id=diner, code=code,
        status=OrderStatus.preparing, subtotal_paise=24000, tax_paise=1200,
        delivery_paise=3900, total_paise=29100,
    )
    db.add(order)
    await db.commit()
    return order


@pytest.mark.parametrize("classified", [False, True])
async def test_tracking_uses_live_flow_and_persists_its_token(
    chat, db, restaurant, monkeypatch, classified,
):
    order = await make_order(db, restaurant.id)
    if classified:
        async def pipeline(*args):
            return SimpleNamespace(intent="order_status", duplicate=False)
        monkeypatch.setattr(webhooks, "handle_message", pipeline)
    await send("How far has dinner got?" if classified else "where is my order")
    (reply,) = chat.recorder.sent
    parameters = reply["interactive"]["action"]["parameters"]
    assert parameters["flow_id"] == "tracking-flow"
    assert parameters["flow_action"] == "data_exchange"
    assert (await tracking.resolve(db, parameters["flow_token"])).id == order.id


async def test_tracking_choice_and_selection_are_scoped_to_the_diner(
    chat, db, restaurant, other_restaurant,
):
    first = await make_order(db, restaurant.id)
    await make_order(db, restaurant.id, code="NDTEST2")
    await make_order(db, restaurant.id, code="NDOTHER1", diner=OTHER_DINER)
    await make_order(db, other_restaurant.id, code="NDOTHER2")
    await send("track my order")
    rows = chat.recorder.sent[0]["interactive"]["action"]["sections"][0]["rows"]
    assert {row["id"] for row in rows} == {"track:NDTEST1", "track:NDTEST2"}
    await send(first.code, button=f"track:{first.code}", wamid="wamid.PICK")
    token = chat.recorder.sent[-1]["interactive"]["action"]["parameters"]["flow_token"]
    assert (await tracking.resolve(db, token)).id == first.id
    await send("NDOTHER1", button="track:NDOTHER1", wamid="wamid.FORGED")
    assert "couldn't find" in chat.recorder.sent[-1]["text"]["body"]


async def test_tracker_send_failure_preserves_the_previous_link(chat, db, restaurant):
    order = await make_order(db, restaurant.id)
    previous_token = tracking.mint_link(order)
    await db.commit()
    chat.recorder.refuse_flow = True
    await send("track order")
    assert "being cooked" in chat.recorder.sent[0]["text"]["body"]
    assert (await tracking.resolve(db, previous_token)).id == order.id


async def test_completed_order_can_still_be_tracked(chat, db, restaurant):
    order = await make_order(db, restaurant.id)
    order.status = OrderStatus.completed
    await db.commit()
    await send("track my order")
    parameters = chat.recorder.sent[0]["interactive"]["action"]["parameters"]
    assert (await tracking.resolve(db, parameters["flow_token"])).id == order.id


async def test_no_configured_tracker_returns_database_status(chat, db, restaurant):
    await make_order(db, restaurant.id)
    chat.account.tracking_flow_id = None
    await db.commit()
    await send("track my order")
    assert "being cooked" in chat.recorder.sent[0]["text"]["body"]


async def test_no_configured_cart_flow_uses_address_prompt(chat, filled_cart, db):
    chat.account.cart_flow_id = None
    await db.commit()
    await send("checkout")
    assert chat.recorder.sent[0].get("interactive", {}).get("type") != "flow"
    assert await navigation.awaiting_address(db, chat.account.restaurant_id, DINER)


@pytest.mark.parametrize("text", [
    "add two naan to my cart", "remove my cart items", "change my order to two naan",
    "change delivery address to 12 Main Street", "do not place my order",
])
def test_navigation_shortcuts_do_not_swallow_content(text):
    assert not navigation.looks_like_cart_view(text)
    assert not navigation.looks_like_address_view(text)
    assert not navigation.looks_like_checkout(text)


# ============ the intent the address gate used to eat ============
#
# ⚠️ EVERY TEST HERE PINS A WAY THE DINER'S OWN WORDS WERE DESTROYED. The gate
# routes each typed message to `AddressNavigation.typed` while the diner is
# being asked where to deliver, and its only test was
# `looks_like_an_address` — length alone, ten characters.


async def _await_address(db, restaurant_id):
    """Put the diner where the gate is armed."""
    session = DinerSession(
        restaurant_id=restaurant_id,
        diner_wa_id=DINER,
        stage=navigation.ADDRESS_STAGE,
    )
    db.add(session)
    await db.commit()
    return session


async def test_adding_food_mid_checkout_is_not_sent_to_google(
    chat, db, monkeypatch, filled_cart
):
    """⚠️ "also add two naans" IS EIGHTEEN CHARACTERS.

    It passed `looks_like_an_address`, went to Google Places as an address,
    matched nothing, and the diner was told "I couldn't find that address on
    the map." The naans were never added and the message was gone.
    """
    await _await_address(db, chat.account.restaurant_id)

    geocoded: list[str] = []

    async def suggest(self, restaurant, typed, **kwargs):
        geocoded.append(typed)
        return []

    monkeypatch.setattr(navigation.AddressResolver, "suggest", suggest)

    reached = []

    async def pipeline(body, *args, **kwargs):
        reached.append(body.message)
        return SimpleNamespace(
            duplicate=False, intent="add_item", effect=Effect.mutated,
            reply=None, needs_options_item_id=None, cart=None,
        )

    monkeypatch.setattr(webhooks, "handle_message", pipeline)

    await send("also add two naans", wamid="wamid.LATEADD")

    assert geocoded == [], "the food request must never reach Google"
    assert reached == ["also add two naans"], "it reaches the cart pipeline"


async def test_a_real_address_still_reaches_the_address_handler(
    chat, db, monkeypatch
):
    """⚠️ THE CONTROL. Guarding against the bug must not break the feature —
    an address has no verb, which is exactly what the predicate keys on."""
    await _await_address(db, chat.account.restaurant_id)

    geocoded: list[str] = []

    async def suggest(self, restaurant, typed, **kwargs):
        geocoded.append(typed)
        return []

    monkeypatch.setattr(navigation.AddressResolver, "suggest", suggest)

    await send("Flat 402, Sai Residency, Road No 5", wamid="wamid.REALADDR")

    assert geocoded == ["Flat 402, Sai Residency, Road No 5"]


async def test_a_late_add_returns_to_the_address_not_the_cart(
    chat, db, monkeypatch, filled_cart
):
    """They were mid-checkout. Reopening the cart flow would overwrite `stage`
    and make them enter their address again because they added a naan."""
    await _await_address(db, chat.account.restaurant_id)

    async def pipeline(body, *args, **kwargs):
        return SimpleNamespace(
            duplicate=False, intent="add_item", effect=Effect.mutated,
            reply=None, needs_options_item_id=None, cart=None,
        )

    monkeypatch.setattr(webhooks, "handle_message", pipeline)

    await send("add one more naan", wamid="wamid.LATEADD2")

    sent = chat.recorder.sent
    assert sent, "the diner is answered"
    body = str(sent[-1])
    assert "address" in body.lower() or "deliver" in body.lower(), (
        "they are returned to the address step, not dropped at the cart"
    )


async def test_forget_me_works_mid_checkout(chat, db, monkeypatch):
    """⚠️ A COMPLIANCE PROMISE, NOT A CONVENIENCE. `consent.py` says "Reply
    FORGET ME any time"; the check sat BELOW the address gate, so mid-checkout
    "forget me" (nine characters) came back as "that doesn't look like an
    address" and "forget my data" was sent to Google."""
    await _await_address(db, chat.account.restaurant_id)

    erased: list[str] = []

    async def forget(db_, wa_id):
        erased.append(wa_id)
        return 3

    from app.taste import consent as taste_consent

    monkeypatch.setattr(taste_consent, "forget", forget)

    async def suggest(self, restaurant, typed, **kwargs):
        pytest.fail(f"FORGET ME must never be geocoded, got {typed!r}")

    monkeypatch.setattr(navigation.AddressResolver, "suggest", suggest)

    await send("forget me", wamid="wamid.FORGET1")

    assert erased == [DINER]


async def test_my_address_shows_the_address_book(chat, db):
    """⚠️ THE PHRASE THAT HID THE THING IT ASKED FOR. "my address" routed to
    `new_address=True`, which sets `saved = []` — so the one thing a diner says
    to REUSE an address was what made them type it again."""
    assert navigation.looks_like_address_view("my address")
    assert not navigation.wants_new_address("my address")
    assert navigation.wants_new_address("change my address")


# ============ one slot per form, not one slot ============


async def test_a_customize_form_does_not_eat_a_pending_address(
    chat, db, restaurant, menu, monkeypatch
):
    """⚠️ THE DINER RETYPED THEIR WHOLE ADDRESS FOR THIS.

    `pending_flow` held one form at a time. Type an address → get Google's
    "which one is yours?" list → tap a dish with options → the candidate list
    was gone, and tapping a suggestion afterwards hit `_picked`'s "no pending"
    branch and returned them to the address question with everything they had
    typed discarded.
    """
    from app.chat.places import Suggestion

    async def suggest(self, restaurant_, typed, **kwargs):
        return [Suggestion(place_id="place-1", title="Sai Residency", subtitle="Road No 5")]

    monkeypatch.setattr(navigation.AddressResolver, "suggest", suggest)

    # 1. An address is typed and Google answers with candidates.
    await navigation.AddressNavigation(db).from_text(
        restaurant, DINER, "Sai Residency Road No 5", house="402", save=False,
    )
    session = await navigation._session(db, restaurant.id, DINER)
    assert navigation._slot(session, navigation.ADDRESS_SLOT)["candidates"]

    # 2. The diner now taps a dish that asks a question.
    item = menu["chicken_biryani"]
    session = await navigation._session(db, restaurant.id, DINER)
    navigation._put_slot(session, navigation.CUSTOMIZE_SLOT, {"item_id": item.id})
    await db.commit()

    # 3. The address candidates must still be there.
    session = await navigation._session(db, restaurant.id, DINER)
    address = navigation._slot(session, navigation.ADDRESS_SLOT)
    assert address.get("candidates") == ["place-1"], "the address survived"
    assert address.get("house") == "402"
    assert address.get("save") is False
    assert navigation._slot(session, navigation.CUSTOMIZE_SLOT)["item_id"] == item.id


async def test_clearing_one_form_leaves_the_others(chat, db, restaurant):
    """Each clear is scoped. A cart submission must not throw away an address
    list the diner is still looking at."""
    session = await navigation._session(db, restaurant.id, DINER)
    navigation._put_slot(session, navigation.CART_SLOT, {"flow_token": "t1"})
    navigation._put_slot(session, navigation.ADDRESS_SLOT, {"candidates": ["p"]})
    await db.commit()

    navigation._drop_slot(session, navigation.CART_SLOT)
    await db.commit()

    assert navigation._slot(session, navigation.CART_SLOT) == {}
    assert navigation._slot(session, navigation.ADDRESS_SLOT) == {"candidates": ["p"]}


async def test_a_form_open_across_the_deploy_still_submits(chat, db, restaurant):
    """⚠️ A DINER MID-FORM WHEN THIS SHIPS holds the pre-namespace shape.

    Without the legacy read their open Flow would submit into "unrecognised
    token" and dump them at the cart summary — the same courtesy
    `render.ADDR_RAW` is kept for.
    """
    session = await navigation._session(db, restaurant.id, DINER)
    session.pending_flow = {
        "kind": navigation.CART_KIND, "flow_token": "old-token", "slots": {"q1": 3},
    }
    await db.commit()

    stored = navigation._slot(session, navigation.CART_SLOT)

    assert stored["flow_token"] == "old-token", "the pre-deploy token still reads"
    assert stored["slots"] == {"q1": 3}
