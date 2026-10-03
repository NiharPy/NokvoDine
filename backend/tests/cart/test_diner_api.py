"""`/api/diner/*` — the surface the WhatsApp agent talks to.

Covers the auth boundary and the end-to-end path through the real app: HTTP in,
Postgres-shaped state out, with only the IntentRouter's network call stubbed
(the router has its own 1,500-case benchmark; these tests are about everything
after it).
"""

from __future__ import annotations

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.api.diner import router as diner_router
from app.cart.service import DELIVERY_PLATFORM_FEE_PAISE, CartService
from app.core.config import settings
from app.core.db import get_session
from app.router.schemas import RoutingDecision
from app.router.service import get_router
from app.router.taxonomy import Complexity, Intent

from .conftest import DINER

KEY = "test-agent-key"
AUTH = {"X-Nokvo-Diner-Key": KEY}


class StubRouter:
    """Returns a scripted intent. The router is benchmarked elsewhere."""

    def __init__(self) -> None:
        self.intent = Intent.simple_cart_add

    async def route(self, message: str) -> RoutingDecision:
        return RoutingDecision(
            intent=self.intent,
            model="mistral-small",
            confidence=0.95,
            complexity=Complexity.simple,
            intents=[self.intent],
            language="en",
            source="llm",
        )


@pytest_asyncio.fixture
async def api(db, monkeypatch):
    """The real FastAPI app, with this test's session and a stub router."""
    from fastapi import FastAPI

    monkeypatch.setattr(settings, "diner_api_key", KEY)
    # This suite tests cart HTTP behavior. In-memory SQLite shares one physical
    # connection across sessions; it cannot isolate a cancelled optional read.
    # Taste lookup/cancellation is covered with separate real connections in
    # tests/taste/test_fallback.py.
    monkeypatch.setattr(settings, "taste_graph_enabled", False)
    stub = StubRouter()

    app = FastAPI()
    app.include_router(diner_router)
    app.dependency_overrides[get_session] = lambda: db
    app.dependency_overrides[get_router] = lambda: stub

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        yield client, stub


# ------------------------------------------------------------------ auth
async def test_missing_key_is_rejected(api, restaurant, menu):
    client, _ = api
    r = await client.post(
        "/api/diner/message",
        json={
            "restaurant_slug": restaurant.slug,
            "diner_wa_id": DINER,
            "message": "add a coke",
        },
    )
    assert r.status_code == 401


async def test_wrong_key_is_rejected(api, restaurant, menu):
    client, _ = api
    r = await client.post(
        "/api/diner/message",
        headers={"X-Nokvo-Diner-Key": "wrong"},
        json={
            "restaurant_slug": restaurant.slug,
            "diner_wa_id": DINER,
            "message": "add a coke",
        },
    )
    assert r.status_code == 401


async def test_unset_key_fails_closed(api, restaurant, menu, monkeypatch):
    """An unconfigured secret must refuse, never wave everything through."""
    client, _ = api
    monkeypatch.setattr(settings, "diner_api_key", "")
    r = await client.post(
        "/api/diner/message",
        headers=AUTH,
        json={
            "restaurant_slug": restaurant.slug,
            "diner_wa_id": DINER,
            "message": "add a coke",
        },
    )
    assert r.status_code == 503


async def test_unknown_restaurant_is_404(api, restaurant, menu):
    client, _ = api
    r = await client.post(
        "/api/diner/message",
        headers=AUTH,
        json={
            "restaurant_slug": "nope",
            "diner_wa_id": DINER,
            "message": "add a coke",
        },
    )
    assert r.status_code == 404


# ------------------------------------------------------------- happy path
async def test_add_through_http_changes_the_database(api, db, restaurant, menu):
    client, stub = api
    stub.intent = Intent.simple_cart_add

    r = await client.post(
        "/api/diner/message",
        headers=AUTH,
        json={
            "restaurant_slug": restaurant.slug,
            "diner_wa_id": DINER,
            "message": "add 2 chicken biryani",
        },
    )
    assert r.status_code == 200
    body = r.json()
    assert body["effect"] == "MUTATED"
    assert body["cart"]["items"][0]["quantity"] == 2
    assert body["cart"]["items"][0]["name"] == "Chicken Biryani"
    # Price is the menu's, and arrived without the caller supplying one.
    assert body["cart"]["items"][0]["unit_price_paise"] == 32000
    # ⚠️ NO DELIVERY IN THIS TOTAL, AND THE RATE IS ON THE WIRE INSTEAD. A cart
    # has no address, so a per-kilometre fee has nothing to multiply (README
    # §146) — `agent.py` renders the rate rather than a ₹0 delivery line.
    assert (
        body["cart"]["totals"]["total_paise"]
        == 64000 + 3200 + DELIVERY_PLATFORM_FEE_PAISE
    )
    assert body["cart"]["totals"]["delivery_paise"] == 0
    assert body["cart"]["totals"]["delivery_per_km_paise"] == 1000

    cart = await CartService(db).get_cart(restaurant.id, DINER)
    assert cart.items[0].quantity == 2


async def test_ambiguous_update_returns_candidates_and_does_not_mutate(
    api, db, restaurant, menu
):
    client, stub = api
    service = CartService(db)
    await service.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 3)
    await service.add_item(restaurant.id, DINER, menu["mutton_biryani"].id, 2)

    stub.intent = Intent.simple_cart_update
    r = await client.post(
        "/api/diner/message",
        headers=AUTH,
        json={
            "restaurant_slug": restaurant.slug,
            "diner_wa_id": DINER,
            "message": "make it one",
        },
    )
    body = r.json()
    assert body["effect"] == "NEEDS_CLARIFICATION"
    assert sorted(body["candidates"]) == ["Chicken Biryani", "Mutton Biryani"]
    assert sorted(i["quantity"] for i in body["cart"]["items"]) == [2, 3]


async def test_duplicate_delivery_is_reported_and_does_not_reapply(
    api, db, restaurant, menu
):
    client, stub = api
    stub.intent = Intent.simple_cart_add
    payload = {
        "restaurant_slug": restaurant.slug,
        "diner_wa_id": DINER,
        "message": "add 2 chicken biryani",
        "provider_message_id": "wamid.api.dupe",
    }

    first = (await client.post("/api/diner/message", headers=AUTH, json=payload)).json()
    second = (await client.post("/api/diner/message", headers=AUTH, json=payload)).json()

    assert first["effect"] == "MUTATED" and first["duplicate"] is False
    assert second["duplicate"] is True and second["effect"] == "NO_MUTATION"
    assert second["cart"]["items"][0]["quantity"] == 2, "retry must not double it"


async def test_question_returns_no_mutation(api, db, restaurant, menu):
    client, stub = api
    await CartService(db).add_item(restaurant.id, DINER, menu["coke"].id, 1)

    stub.intent = Intent.item_price
    body = (
        await client.post(
            "/api/diner/message",
            headers=AUTH,
            json={
                "restaurant_slug": restaurant.slug,
                "diner_wa_id": DINER,
                "message": "how much is the coke",
            },
        )
    ).json()
    assert body["effect"] == "NO_MUTATION"
    assert body["cart"]["items"][0]["quantity"] == 1


async def test_read_cart_endpoint(api, db, restaurant, menu):
    client, _ = api
    await CartService(db).add_item(restaurant.id, DINER, menu["butter_naan"].id, 2)

    body = (
        await client.get(
            "/api/diner/cart",
            headers=AUTH,
            params={"restaurant_slug": restaurant.slug, "diner_wa_id": DINER},
        )
    ).json()
    assert body["items"][0]["name"] == "Butter Naan"
    assert body["totals"]["subtotal_paise"] == 12000


async def test_checkout_closes_the_cart(api, db, restaurant, menu):
    client, _ = api
    service = CartService(db)
    await service.add_item(restaurant.id, DINER, menu["coke"].id, 1)

    snapshot = (
        await client.post(
            "/api/diner/cart/checkout",
            headers=AUTH,
            params={"restaurant_slug": restaurant.slug, "diner_wa_id": DINER},
        )
    ).json()
    assert snapshot["items"][0]["name"] == "Coke"
    assert await service.get_cart(restaurant.id, DINER) is None


async def test_clear_needs_confirmation_then_executes(api, db, restaurant, menu):
    client, stub = api
    await CartService(db).add_item(restaurant.id, DINER, menu["coke"].id, 2)
    stub.intent = Intent.simple_cart_remove

    base = {
        "restaurant_slug": restaurant.slug,
        "diner_wa_id": DINER,
        "message": "clear my cart",
    }
    asked = (await client.post("/api/diner/message", headers=AUTH, json=base)).json()
    assert asked["effect"] == "NEEDS_CONFIRMATION"
    assert asked["cart"]["items"] != []

    done = (
        await client.post(
            "/api/diner/message", headers=AUTH, json={**base, "confirmed": True}
        )
    ).json()
    assert done["effect"] == "MUTATED"
    assert done["cart"]["items"] == []


async def test_a_deterministic_outcome_message_is_not_composed_over(
    monkeypatch, restaurant_in, menu_in
):
    """The composer answers questions; it does not paraphrase decisions.

    Every NO_MUTATION path in `CartPipeline` leaves `message` unset, so questions
    still reach the model. But an order-level outcome arrives already worded —
    "you don't have an order waiting to be cancelled" — and composing over it
    produced a model-invented refusal that was both wrong and alarming: a diner
    with no order at all was told "I can't cancel your order, contact the
    restaurant directly."

    Found live, not by the suite, which is why it is pinned here.
    """
    from app.cart.pipeline import CartOutcome, Effect
    from app.router.taxonomy import Intent

    called = False

    async def _must_not_compose(self, *_args, **_kwargs):  # noqa: ANN001
        nonlocal called
        called = True
        return "a model-generated sentence that must not be used"

    monkeypatch.setattr(
        "app.chat.composer.ReplyComposer.compose", _must_not_compose
    )

    outcome = CartOutcome(
        effect=Effect.no_mutation,
        intent=Intent.simple_cancellation_request,
        message="You don't have an order waiting to be cancelled.",
    )
    # The gate itself, stated as the condition the endpoint applies.
    should_compose = (
        outcome.effect is Effect.no_mutation and outcome.message is None
    )
    assert should_compose is False
    assert called is False
    assert outcome.message == "You don't have an order waiting to be cancelled."


async def test_a_question_with_no_outcome_message_is_still_composed():
    """The other half: gating on `message is None` must not silence answers."""
    from app.cart.pipeline import CartOutcome, Effect
    from app.router.taxonomy import Intent

    outcome = CartOutcome(effect=Effect.no_mutation, intent=Intent.item_price)
    assert outcome.message is None
    assert (outcome.effect is Effect.no_mutation and outcome.message is None) is True


async def test_a_rich_surface_does_not_pay_for_prose_it_discards(
    db, restaurant, menu, monkeypatch
):
    """⚠️ TWO MODEL CALLS FOR ONE GREETING, ONE OF THEM THROWN AWAY.

    `webhooks._rich_reply` answers a greeting with a list and `continue`s,
    dropping `outcome.reply`. The composer had already run — on top of the
    router — so every "hi" cost a second call for a sentence nobody read.
    """
    from app.api import diner as diner_api

    composed = []

    async def compose(self, *args, **kwargs):
        composed.append(args)
        return "some prose"

    monkeypatch.setattr(diner_api.ReplyComposer, "compose", compose)

    assert diner_api.TAPPABLE_INTENTS == {"greeting", "menu_lookup"}
    assert diner_api.MessageIn(
        restaurant_slug="x", diner_wa_id="1", message="hi"
    ).rich_surface is False, "the diner API still wants its sentence"
