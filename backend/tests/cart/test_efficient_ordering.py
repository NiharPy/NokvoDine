"""Short ordering journeys keep the same cart, ownership and pricing guards."""
import json
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import pytest
from pydantic import ValidationError
from sqlalchemy import select

from app.api import webhooks
from app.cart import batch
from app.cart.commands import CartAdd
from app.cart.errors import CartError
from app.cart.pipeline import Effect
from app.cart.service import CartService
from app.chat import checkout, menu_picker, navigation
from app.core.config import settings
from app.models.address import DinerAddress
from app.models.cart import CartItem
from app.models.order import Order
from app.models.whatsapp import ChannelProvider
from tests.cart.conftest import DINER
from tests.cart.test_customize_flow import _group
from tests.cart.test_flow_dispatch import chat, send  # noqa: F401
from tests.cart.test_pipeline import decision
from app.router.taxonomy import Intent


@pytest.fixture(autouse=True)
def pilot(monkeypatch):
    monkeypatch.setattr(settings, "ordering_fast_checkout", True)
    monkeypatch.setattr(settings, "ordering_batch_enabled", True)
    monkeypatch.setattr(settings, "ordering_pilot_restaurant_ids", [])


async def home(db, restaurant):
    address = DinerAddress(restaurant_id=restaurant.id, diner_wa_id=DINER,
        raw="Flat 4, Test Building, Hyderabad", label="Home", latitude=17.4, longitude=78.4,
        house_number="4", landmark="Near the park")
    db.add(address)
    restaurant.flat_delivery_fee = True
    await db.commit()
    return address


def confirmation(replies):
    """The primary control of the most recent BUTTONS message.

    ⚠️ NOT `replies[-1]`. Every order view is now followed by the add-items
    list, so the controls are the second-to-last message rather than the last.
    Searching for the buttons makes these tests count ACTIONS — which is what
    they exist to pin — instead of message positions, which are presentation.
    """
    found = [
        r for r in replies
        if r.get("interactive", {}).get("type") == "button"
    ]
    assert found, "no buttons message among the replies"
    return found[-1]["interactive"]["action"]["buttons"][0]["reply"]["id"]


def latest(replies):
    """The order view itself, skipping the add-items list that trails it."""
    for reply in reversed(replies):
        if reply.get("interactive", {}).get("type") != "list":
            return reply
    return replies[-1]



async def _fresh_session(db, restaurant_id):
    """Re-read the diner's session, defeating the identity map.

    ⚠️ `handle_inbound` commits on ITS OWN session. Without `populate_existing`
    the test's map hands back the row as it was before, and an assertion about
    what the handler just wrote passes or fails on stale data. `expire_all()` is
    the wrong tool here — it triggers lazy IO outside the greenlet.
    """
    from app.models.messaging import DinerSession

    return (await db.execute(
        select(DinerSession).where(
            DinerSession.restaurant_id == restaurant_id,
            DinerSession.diner_wa_id == DINER,
        ).execution_options(populate_existing=True)
    )).scalar_one()


async def test_saved_address_journey_with_late_add_takes_five_actions(chat, db, restaurant, menu):
    chat.account.menu_flow_id = "menu-flow"
    await home(db, restaurant)
    # 1: Open the quantity picker.
    await send("Add items", button="more:last", wamid="journey1")
    params = chat.recorder.sent[-1]["interactive"]["action"]["parameters"]
    session = await navigation._session(db, restaurant.id, DINER)
    stored = navigation._slot(session, menu_picker.SLOT)
    slot = next(k for k, v in stored["slots"].items() if v == menu["butter_naan"].id)
    response = {"flow_token": params["flow_token"], slot: "4"}
    from app.messaging.inbox import envelope
    # 2: Select several items/quantities in one form submission.
    await webhooks.handle_inbound(envelope("flow-phone", {
        "id": "journey2", "from": DINER, "type": "interactive", "interactive": {
            "type": "nfm_reply", "nfm_reply": {"response_json": json.dumps(response)}
        }}), ChannelProvider.gupshup)
    # 3: Checkout reuses Home and shows final fees without an address question.
    await send("Checkout", button="checkout", wamid="journey3")
    old = confirmation(chat.recorder.sent)
    assert "Deliver to" in str(latest(chat.recorder.sent))
    assert not (await db.execute(select(Order))).scalars().all()
    # 4: Add a late item from an earlier menu, retaining the address.
    await send("Coke", button="item:coke", wamid="journey4")
    current = confirmation(chat.recorder.sent)
    assert current != old
    assert "Near the park" in str(latest(chat.recorder.sent))
    # 5: A single final confirmation places the current cart.
    await send("Confirm", button=current, wamid="journey5")
    order = (await db.execute(select(Order))).scalar_one()
    assert "Test Building" in order.delivery_address_text
    assert "with the kitchen" in str(latest(chat.recorder.sent))
    await send("Confirm", button=current, wamid="journey6-replay")
    assert len((await db.execute(select(Order))).scalars().all()) == 1


async def test_changed_cart_requires_new_confirmation(db, restaurant, menu):
    address = await home(db, restaurant)
    carts = CartService(db)
    await carts.add_item(restaurant.id, DINER, menu["butter_naan"].id, 4)
    replies = await checkout.review(db, restaurant, DINER, address)
    token = confirmation(replies).split(":")[-1]
    await carts.add_item(restaurant.id, DINER, menu["coke"].id)
    refreshed = await checkout.confirm(db, restaurant, DINER, token)
    assert confirmation(refreshed) != confirmation(replies)
    assert not (await db.execute(select(Order))).scalars().all()


async def test_expired_quote_is_reviewed_not_placed(db, restaurant, menu):
    address = await home(db, restaurant)
    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 4)
    replies = await checkout.review(db, restaurant, DINER, address)
    session = await navigation._session(db, restaurant.id, DINER)
    pending = navigation._slot(session, checkout.SLOT)
    navigation._put_slot(session, checkout.SLOT, {**pending,
        "expires_at": (datetime.now(UTC) - timedelta(minutes=1)).isoformat()})
    await db.commit()
    await checkout.confirm(db, restaurant, DINER, confirmation(replies).split(":")[-1])
    assert not (await db.execute(select(Order))).scalars().all()


@pytest.mark.parametrize("typed", ["Home", "same address", "Flat 4, Test Building, Hyderabad"])
async def test_verified_address_aliases_skip_google(db, restaurant, menu, monkeypatch, typed):
    await home(db, restaurant)
    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 4)
    async def forbidden(*args, **kwargs):
        pytest.fail("verified saved address must not be geocoded again")
    monkeypatch.setattr(navigation.AddressResolver, "suggest", forbidden)
    replies = await navigation.AddressNavigation(db).typed(restaurant, DINER, typed)
    assert confirmation(replies).startswith("addr:confirm:")


async def test_unverified_address_never_bypasses_verification_in_pilot(db, restaurant, menu):
    address = await home(db, restaurant)
    address.latitude = address.longitude = None
    await db.commit()
    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 4)
    replies = await navigation.AddressNavigation(db).use_saved(restaurant, DINER, address)
    assert "verified" in str(replies) or "map" in str(replies)
    assert not (await db.execute(select(Order))).scalars().all()


async def test_batch_rolls_back_earlier_add_when_last_item_fails(db, restaurant, menu):
    carts = CartService(db)
    await carts.add_item(restaurant.id, DINER, menu["coke"].id, 99)
    with pytest.raises(CartError):
        await carts.add_items_atomic(restaurant.id, DINER, [
            CartAdd(menu_item_id=menu["butter_naan"].id, quantity=2),
            CartAdd(menu_item_id=menu["coke"].id, quantity=1),
        ])
    lines = (await db.execute(select(CartItem))).scalars().all()
    assert len(lines) == 1 and lines[0].quantity == 99


async def test_ambiguous_batch_keeps_other_items_until_clarified(db, restaurant, menu, monkeypatch):
    async def extracted(*args):
        return batch.BatchRequest(items=[batch.ItemRequest(item_reference="biryani", quantity=2),
                                        batch.ItemRequest(item_reference="Butter Naan", quantity=3)])
    monkeypatch.setattr(batch, "extract", extracted)
    outcome = await batch.handle(db, decision(Intent.multi_item_order), "two biryani and three naan", restaurant.id, DINER)
    assert outcome.effect is Effect.needs_clarification
    assert not (await db.execute(select(CartItem))).scalars().all()
    outcome = await batch.clarify(db, restaurant.id, DINER, "Chicken Biryani")
    assert outcome.effect is Effect.mutated
    lines = (await db.execute(select(CartItem))).scalars().all()
    assert sorted(line.quantity for line in lines) == [2, 3]


async def test_batch_options_preserve_quantities_and_other_items(db, restaurant, menu, monkeypatch):
    item = menu["chicken_biryani"]
    group = await _group(db, restaurant, item, "Size", min_select=1,
                         options=(("Regular", 0), ("Large", 6000)))
    async def extracted(*args):
        return batch.BatchRequest(items=[batch.ItemRequest(item_reference=item.name, quantity=2),
                                        batch.ItemRequest(item_reference="Butter Naan", quantity=3)])
    monkeypatch.setattr(batch, "extract", extracted)
    outcome = await batch.handle(db, decision(Intent.multi_item_order), "order", restaurant.id, DINER)
    outcome.needs_options_quantity = outcome.command.quantity
    await navigation.CustomizeFlow(db).from_outcome(SimpleNamespace(customize_flow_id="custom"), restaurant, DINER, outcome)
    session = await navigation._session(db, restaurant.id, DINER)
    stored = navigation._slot(session, navigation.CUSTOMIZE_SLOT)
    assert stored["quantity"] == 2
    assert not (await db.execute(select(CartItem))).scalars().all()
    await navigation.CustomizeFlow(db).submitted(restaurant, DINER, {"r1": str(group.options[1].id)}, stored)
    lines = (await db.execute(select(CartItem))).scalars().all()
    assert sorted(line.quantity for line in lines) == [2, 3]
    assert next(line for line in lines if line.menu_item_id == item.id).options_paise == 6000


@pytest.mark.parametrize("extra", [{"menu_item_id": 1}, {"price": 1}, {"quantity": True}, {"quantity": 100}])
def test_model_cannot_supply_ids_prices_or_invalid_quantity(extra):
    with pytest.raises(ValidationError):
        batch.ItemRequest.model_validate({"item_reference": "Coke", "quantity": 1, **extra})


def test_versioned_order_flow_and_menu_payload_shape():
    from app.chat.flow import flow_json
    assert '"label": "Review order"' in json.dumps(flow_json(review_first=True))
    definition = menu_picker.flow_json()
    assert len(definition["screens"]) == 1
    form = definition["screens"][0]["layout"]["children"][0]
    assert len(form["init-values"]) == menu_picker.SIZE
    assert form["children"][-1]["on-click-action"]["name"] == "complete"


async def test_fast_checkout_still_works_without_a_places_key(
    db, restaurant, menu, monkeypatch
):
    """⚠️ A MISSING KEY MUST NOT BECOME A RESTAURANT THAT CANNOT TAKE ORDERS.

    `checkout.review` refused any address with no coordinates. `Places.configured`
    states the opposite rule outright: "An unconfigured deployment must behave
    EXACTLY like one where Google found nothing … rather than like one that is
    broken. That is what makes this feature safe to ship before the key exists."

    With no key NO address is ever geocoded, so the refusal turned every fast
    checkout into "I couldn't find that address on the map".
    """
    from app.chat import checkout as checkout_mod
    from app.chat.address import AddressResolver
    from app.models.address import DinerAddress

    monkeypatch.setattr(
        AddressResolver, "configured", property(lambda self: False)
    )
    ungeocoded = DinerAddress(
        restaurant_id=restaurant.id, diner_wa_id=DINER,
        raw="Flat 4, Test Building, Hyderabad",
    )
    db.add(ungeocoded)
    restaurant.flat_delivery_fee = True
    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 8)
    await db.commit()

    replies = await checkout_mod.review(db, restaurant, DINER, ungeocoded)

    assert "short of the minimum" not in str(replies), "the cart clears the minimum"
    assert "couldn't find that address" not in str(replies), (
        "no key must not mean no orders"
    )


async def test_fast_checkout_still_demands_a_geocode_when_there_is_a_key(
    db, restaurant, menu, monkeypatch
):
    """The control: with a key, README §75's rule stands."""
    from app.chat import checkout as checkout_mod
    from app.chat.address import AddressResolver
    from app.models.address import DinerAddress

    monkeypatch.setattr(
        AddressResolver, "configured", property(lambda self: True)
    )
    ungeocoded = DinerAddress(
        restaurant_id=restaurant.id, diner_wa_id=DINER, raw="Somewhere unverified",
    )
    db.add(ungeocoded)
    restaurant.flat_delivery_fee = True
    # Over the minimum, or the cart check answers first and proves nothing.
    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 8)
    await db.commit()

    replies = await checkout_mod.review(db, restaurant, DINER, ungeocoded)

    assert "couldn't find that address" in str(replies)


async def test_two_dishes_one_with_required_options_takes_five_actions(
    chat, db, restaurant, menu
):
    """⚠️ THE JOURNEY THE BASELINE PUT AT SIXTEEN ACTIONS.

    Two dishes, one of which must be customized, for a diner with a saved
    address. The plan's target is 5-6 and the number is ASSERTED rather than
    described — an action count nobody counts is an aspiration.

    An "action" is one inbound message from the diner: a tap, a typed message,
    or one Flow submission. Opening a Flow CTA sends nothing inbound, which is
    why it is not counted (and why the 9/16 baseline figures, which did count
    it, are not directly comparable).

    What collapses the sixteen: both dishes and their quantities arrive in ONE
    picker submission, the dish needing options opens its form directly rather
    than via a "Customize?" card, and checkout reuses the saved address without
    asking.
    """
    from app.messaging.inbox import envelope
    from tests.cart.test_customize_flow import _group

    chat.account.menu_flow_id = "menu-flow"
    chat.account.customize_flow_id = "customize-flow"
    spice = await _group(
        db, restaurant, menu["chicken_biryani"], "Spice", min_select=1,
        options=(("Medium", 0), ("Hot", 0)),
    )
    await home(db, restaurant)

    actions = 0

    # 1. Ask for the menu.
    await send("Add items", button="more:last", wamid="two1")
    actions += 1
    params = chat.recorder.sent[-1]["interactive"]["action"]["parameters"]
    stored = navigation._slot(
        await _fresh_session(db, restaurant.id), menu_picker.SLOT
    )
    naan = next(k for k, v in stored["slots"].items() if v == menu["butter_naan"].id)
    biryani = next(
        k for k, v in stored["slots"].items() if v == menu["chicken_biryani"].id
    )

    # 2. Both dishes and their quantities, in ONE submission.
    await webhooks.handle_inbound(envelope("flow-phone", {
        "id": "two2", "from": DINER, "type": "interactive", "interactive": {
            "type": "nfm_reply", "nfm_reply": {"response_json": json.dumps(
                {"flow_token": params["flow_token"], naan: "2", biryani: "1"}
            )}}}), ChannelProvider.gupshup)
    actions += 1

    customize = navigation._slot(
        await _fresh_session(db, restaurant.id), navigation.CUSTOMIZE_SLOT
    )
    assert customize, "the dish needing options asks directly, with no card first"

    # 3. Answer the required group. Slot names are 1-indexed; the stored map
    #    says which group each belongs to.
    slot = next(k for k, v in customize["slots"].items()
                if v == spice.id and k.startswith("r"))
    await webhooks.handle_inbound(envelope("flow-phone", {
        "id": "two3", "from": DINER, "type": "interactive", "interactive": {
            "type": "nfm_reply", "nfm_reply": {"response_json": json.dumps(
                {"flow_token": customize["flow_token"], slot: str(spice.options[0].id)}
            )}}}), ChannelProvider.gupshup)
    actions += 1

    lines = (await db.execute(
        select(CartItem).execution_options(populate_existing=True)
    )).scalars().all()
    assert len(lines) == 2, (
        "both dishes reach the cart — the held one was not lost while the "
        f"other was being customized; got {[(l.name, l.qty) for l in lines]}"
    )

    # 4. Checkout reuses the saved address and prices it, without asking.
    await send("Checkout", button="checkout", wamid="two4")
    actions += 1
    assert "Deliver to" in str(latest(chat.recorder.sent)), "no address question"
    assert not (await db.execute(select(Order))).scalars().all(), "not placed yet"

    # 5. One confirmation places it.
    await send("Confirm", button=confirmation(chat.recorder.sent), wamid="two5")
    actions += 1

    assert (await db.execute(select(Order))).scalar_one()
    assert actions == 5, f"target is 5-6 actions, took {actions}"


# ============ what the second model call costs, and who can see it ============


async def test_batch_extraction_records_what_it_spent(db, restaurant, monkeypatch):
    """⚠️ THE TRADE IS ONLY DEFENSIBLE IF THE COST IS WATCHED.

    `cart/extract.py` records a MEASURED decision not to put a model here — the
    router already costs p50 ~1.9s and a second call roughly doubles it. Batch
    extraction reverses that. It was reversed invisibly: `accounting.record`
    had exactly one caller, the console SSE endpoint, so no WhatsApp-path model
    spend reached `llm_calls` at all.

    `app/core/limits.py:within_daily_budget` sums `llm_calls` tokens and its
    docstring is blunt that "a rate limit does not bound a bill". A source of
    calls the cap cannot see is a source it cannot cap — and this one fires on
    every ordering message.
    """
    from app.cart import batch
    from app.chat import accounting, dispatcher

    recorded = []

    async def record(attempts, decision, *, restaurant_id=None):
        recorded.append((attempts, restaurant_id))

    async def complete(self, decision, messages, **kwargs):
        return '{"items":[{"item_reference":"naan","quantity":2,"modifier_text":""}]}', [
            SimpleNamespace(model="test-model", status=200, latency_ms=1200,
                            prompt_tokens=800, completion_tokens=40)
        ]

    monkeypatch.setattr(accounting, "record", record)
    monkeypatch.setattr(dispatcher.Dispatcher, "complete", complete)

    request = await batch.extract(decision(Intent.multi_item_order), "two naans", restaurant.id)

    assert request.items[0].quantity == 2
    assert recorded, "the call was recorded"
    attempts, restaurant_id = recorded[0]
    assert restaurant_id == restaurant.id, "attributed to the tenant that spent it"
    assert attempts[0].prompt_tokens == 800, "tokens reach the daily budget"


async def test_a_recording_failure_never_costs_the_order(db, restaurant, monkeypatch):
    """⚠️ NEVER ON THE CRITICAL PATH. A counter that cannot be written must not
    turn a diner's order into an error — the rule `accounting.py` states and
    `OrderService._issue_invoice` follows."""
    from app.cart import batch
    from app.chat import accounting, dispatcher

    async def boom(*args, **kwargs):
        raise RuntimeError("the metrics database is having a day")

    async def complete(self, decision, messages, **kwargs):
        return '{"items":[{"item_reference":"naan","quantity":1,"modifier_text":""}]}', []

    monkeypatch.setattr(accounting, "record", boom)
    monkeypatch.setattr(dispatcher.Dispatcher, "complete", complete)

    request = await batch.extract(
        decision(Intent.multi_item_order), "a naan", restaurant.id
    )

    assert request.items[0].item_reference == "naan", (
        "the order survives a metrics failure"
    )
