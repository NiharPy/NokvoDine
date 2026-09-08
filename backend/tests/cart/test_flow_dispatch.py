"""Chat requests must reach the same Flows as their interactive controls."""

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


@pytest.mark.parametrize("text,button,screen", [
    ("edit my cart", None, flow.CART),
    ("Could you please edit my cart?", None, flow.CART),
    ("Edit cart", render.EDIT, flow.CART),
    ("Checkout", render.CHECKOUT, flow.ADDRESS),
    ("Please add my delivery address", None, flow.ADDRESS),
    ("New address", f"{render.ADDR}:{render.ADDR_NEW}", flow.ADDRESS),
    ("place my order", None, flow.ADDRESS),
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
    if screen == flow.ADDRESS:
        data = parameters["flow_action_payload"]["data"]
        declared = flow.flow_json()["screens"][1]["data"]
        assert set(data) == set(declared)
        assert data["q1"] == "4"
        assert flow.read_response(data, {"q1": filled_cart.id}) == {filled_cart.id: 4}


async def test_navigation_is_not_mistaken_for_a_typed_address(
    chat, filled_cart, db, restaurant,
):
    await navigation.CartNavigation(db)._checkout(restaurant, DINER)
    await send("edit my cart")
    assert chat.recorder.sent[0]["interactive"]["action"]["parameters"][
        "flow_action_payload"
    ]["screen"] == flow.CART


@pytest.mark.parametrize("text,expected_stage", [
    ("add address", navigation.ADDRESS_STAGE), ("edit cart", "new"),
])
async def test_flow_send_refusal_has_a_usable_fallback(
    chat, filled_cart, db, restaurant, text, expected_stage,
):
    chat.recorder.refuse_flow = True
    await send(text)
    assert len(chat.recorder.sent) == 1
    assert chat.recorder.sent[0].get("interactive", {}).get("type") != "flow"
    session = (await db.execute(select(DinerSession).where(
        DinerSession.restaurant_id == restaurant.id, DinerSession.diner_wa_id == DINER,
    ))).scalar_one()
    assert session.stage == expected_stage
    assert session.pending_flow is None


async def test_redelivery_does_not_send_a_second_flow(chat, filled_cart):
    await send("edit cart")
    await send("edit cart")
    assert len(chat.recorder.sent) == 1


async def test_empty_cart_does_not_open_checkout(chat):
    await send("add address")
    assert "cart is empty" in chat.recorder.sent[0]["text"]["body"]


@pytest.mark.parametrize("effect", [Effect.needs_clarification, Effect.mutated])
async def test_cart_result_preserves_questions_and_uses_flow_for_changes(
    chat, filled_cart, monkeypatch, effect,
):
    async def pipeline(*args):
        return SimpleNamespace(
            intent="simple_cart_update", effect=effect, duplicate=False,
            reply="Which item did you mean?", cart=SimpleNamespace(items=[filled_cart]),
        )

    monkeypatch.setattr(webhooks, "handle_message", pipeline)
    await send("make it two")
    (reply,) = chat.recorder.sent
    if effect is Effect.mutated:
        assert reply["interactive"]["type"] == "flow"
    else:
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
