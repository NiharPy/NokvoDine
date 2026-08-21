"""`GET /api/diner/popular` — what people actually order here.

`agent.py` has printed "Here's what people order most:" since it was written,
above a list sorted by `MenuItem.popular` — a boolean a restaurant typed into
`menu.json`. These tests are about the query that makes that sentence true, and
about the two things it must never do: claim popularity it cannot evidence, and
publish how much anyone sells.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient

from app.api.diner import PopularItem, router as diner_router
from app.core.config import settings
from app.core.db import get_session
from app.models.order import Order, OrderItem, OrderStatus

from .conftest import DINER

KEY = "test-agent-key"
AUTH = {"X-Nokvo-Diner-Key": KEY}


@pytest_asyncio.fixture
async def api(db, monkeypatch):
    from fastapi import FastAPI

    monkeypatch.setattr(settings, "diner_api_key", KEY)
    app = FastAPI()
    app.include_router(diner_router)
    app.dependency_overrides[get_session] = lambda: db

    transport = ASGITransport(app=app)
    async with AsyncClient(transport=transport, base_url="http://t") as client:
        yield client


async def place(
    db,
    restaurant,
    lines,
    *,
    status: OrderStatus = OrderStatus.completed,
    days_ago: int = 0,
    is_demo: bool = False,
):
    """One order of `[(MenuItem, qty), ...]`, aged if asked."""
    order = Order(
        restaurant_id=restaurant.id,
        diner_wa_id=DINER,
        code=f"ND{int(datetime.now(UTC).timestamp() * 1e6) % 1_000_000:06d}",
        status=status,
        subtotal_paise=0,
        tax_paise=0,
        delivery_paise=0,
        total_paise=0,
        is_demo=is_demo,
        created_at=datetime.now(UTC) - timedelta(days=days_ago),
    )
    db.add(order)
    await db.commit()
    await db.refresh(order)

    for item, qty in lines:
        db.add(
            OrderItem(
                order_id=order.id,
                menu_item_id=item.id if item is not None else None,
                name=item.name if item is not None else "Delisted Dish",
                price_paise=item.price_paise if item is not None else 10000,
                qty=qty,
            )
        )
    await db.commit()
    return order


async def fetch(client, slug, **params):
    r = await client.get(
        "/api/diner/popular",
        headers=AUTH,
        params={"restaurant_slug": slug, **params},
    )
    assert r.status_code == 200, r.text
    return r.json()


# ------------------------------------------------------------------ the claim


@pytest.mark.asyncio
async def test_no_orders_means_no_claim(api, restaurant, menu):
    """`none` is the whole point of the field.

    An empty list alone would leave the agent free to print "what people order
    most" above nothing. `basis` says there is no evidence, and the agent then
    says "our kitchen's picks" instead.
    """
    body = await fetch(api, restaurant.slug)

    assert body["basis"] == "none"
    assert body["items"] == []


@pytest.mark.asyncio
async def test_ranking_is_by_quantity_not_by_number_of_orders(
    api, db, restaurant, menu
):
    """Three biryanis on one bill is three biryanis sold.

    Counting orders instead would rank a dish nobody buys twice above one that
    every table orders by the plateful.
    """
    await place(db, restaurant, [(menu["chicken_biryani"], 5)])
    await place(db, restaurant, [(menu["paneer_tikka"], 1)])
    await place(db, restaurant, [(menu["paneer_tikka"], 1)])
    await place(db, restaurant, [(menu["paneer_tikka"], 1)])

    body = await fetch(api, restaurant.slug)

    assert [i["name"] for i in body["items"]][:2] == [
        "Chicken Biryani",
        "Paneer Tikka",
    ]


@pytest.mark.asyncio
async def test_a_cancelled_order_never_counts(api, db, restaurant, menu):
    await place(
        db, restaurant, [(menu["mutton_biryani"], 50)], status=OrderStatus.cancelled
    )
    await place(db, restaurant, [(menu["coke"], 1)])

    body = await fetch(api, restaurant.slug)

    assert [i["name"] for i in body["items"]] == ["Coke"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "status",
    [OrderStatus.new, OrderStatus.preparing, OrderStatus.out_for_delivery,
     OrderStatus.completed],
)
async def test_every_state_a_cancellation_did_not_undo_counts(
    api, db, restaurant, menu, status
):
    """The regression `COUNTED` exists to prevent.

    `preparing` and `out_for_delivery` were added on 2026-08-18 and the literal
    tuple in `analytics.py` was never updated, so orders in the kitchen fell
    out of every figure for three days. Parametrised over the enum so a state
    added later fails here rather than going quietly uncounted.
    """
    await place(db, restaurant, [(menu["butter_naan"], 2)], status=status)

    body = await fetch(api, restaurant.slug)

    assert [i["name"] for i in body["items"]] == ["Butter Naan"]


# ------------------------------------------------------- only orderable rows


@pytest.mark.asyncio
async def test_a_best_seller_that_is_off_today_is_not_offered(
    api, db, restaurant, menu
):
    """Every row here is tappable, so every row has to be orderable."""
    await place(db, restaurant, [(menu["chicken_biryani"], 10)])
    await place(db, restaurant, [(menu["coke"], 1)])
    menu["chicken_biryani"].available = False
    await db.commit()

    body = await fetch(api, restaurant.slug)

    assert [i["name"] for i in body["items"]] == ["Coke"]


@pytest.mark.asyncio
async def test_a_delisted_dish_drops_out(api, db, restaurant, menu):
    """`OrderItem.menu_item_id` is ON DELETE SET NULL.

    History keeps the name for the bill; this list cannot offer a dish that no
    longer exists, and the join drops it without a special case. That is the
    reason this groups by `menu_items.id` where `analytics.py` groups by name.
    """
    await place(db, restaurant, [(None, 99)])
    await place(db, restaurant, [(menu["coke"], 1)])

    body = await fetch(api, restaurant.slug)

    assert [i["name"] for i in body["items"]] == ["Coke"]


@pytest.mark.asyncio
async def test_another_restaurants_orders_are_invisible(
    api, db, restaurant, menu, other_restaurant, other_menu
):
    await place(db, other_restaurant, [(other_menu["chicken_biryani"], 40)])
    await place(db, restaurant, [(menu["coke"], 1)])

    body = await fetch(api, restaurant.slug)

    assert [i["name"] for i in body["items"]] == ["Coke"]


# ------------------------------------------------------------------- window


@pytest.mark.asyncio
async def test_a_thin_month_widens_to_all_time_and_says_so(
    api, db, restaurant, menu
):
    """Below the floor, thirty days is not evidence — it is a quiet week."""
    await place(db, restaurant, [(menu["coke"], 1)], days_ago=200)
    await place(db, restaurant, [(menu["butter_naan"], 1)])

    body = await fetch(api, restaurant.slug)

    assert body["basis"] == "all_time"
    assert {i["name"] for i in body["items"]} == {"Coke", "Butter Naan"}


@pytest.mark.asyncio
async def test_enough_recent_orders_narrows_to_the_month(
    api, db, restaurant, menu
):
    """And once it does, last year's favourite stops being first.

    All-time ossifies: a dish that sold well once stays top forever and the
    list stops being news.
    """
    for _ in range(20):
        await place(db, restaurant, [(menu["mutton_biryani"], 5)], days_ago=200)
    for _ in range(6):
        await place(db, restaurant, [(menu["coke"], 1)])

    body = await fetch(api, restaurant.slug)

    assert body["basis"] == "recent"
    assert [i["name"] for i in body["items"]] == ["Coke"]


@pytest.mark.asyncio
async def test_the_window_is_chosen_from_evidence_not_from_row_count(
    api, db, restaurant, menu
):
    """Four recent orders spread over four dishes is still four orders.

    Picking the window by how many ROWS came back would call this a good month
    because the list looked full.
    """
    for slug in ("coke", "butter_naan", "paneer_tikka", "gulab_jamun"):
        await place(db, restaurant, [(menu[slug], 1)])

    assert (await fetch(api, restaurant.slug))["basis"] == "all_time"


# --------------------------------------------------------------- demo orders


@pytest.mark.asyncio
async def test_a_real_restaurants_demo_orders_are_noise(
    api, db, restaurant, menu
):
    """A test order must not shape what a real business's customers are shown."""
    await place(db, restaurant, [(menu["mutton_biryani"], 99)], is_demo=True)
    await place(db, restaurant, [(menu["coke"], 1)])

    body = await fetch(api, restaurant.slug)

    assert [i["name"] for i in body["items"]] == ["Coke"]


@pytest.mark.asyncio
async def test_a_demo_restaurants_demo_orders_are_all_it_has(
    api, db, restaurant, menu
):
    """Excluding them would mean the feature can never demonstrate itself."""
    restaurant.is_demo = True
    await db.commit()
    await place(db, restaurant, [(menu["mutton_biryani"], 3)], is_demo=True)

    body = await fetch(api, restaurant.slug)

    assert [i["name"] for i in body["items"]] == ["Mutton Biryani"]


# ------------------------------------------------------------------ payload


@pytest.mark.asyncio
async def test_the_payload_never_carries_order_volume(api, db, restaurant, menu):
    """Asserted as an EXACT set, and the absences are named on purpose.

    How much a restaurant sells is its own business, and every field here is
    read aloud to whoever messages them. A count cannot leak from a schema that
    has no field for one — this test is what keeps it that way.
    """
    await place(db, restaurant, [(menu["coke"], 7)])

    body = await fetch(api, restaurant.slug)

    assert set(body) == {"restaurant_slug", "basis", "items"}
    assert set(body["items"][0]) == {
        "slug",
        "name",
        "price_paise",
        "description",
        "veg",
        "spice",
    }
    assert not set(PopularItem.model_fields) & {
        "qty",
        "count",
        "orders",
        "revenue_paise",
        "diner_wa_id",
    }


@pytest.mark.asyncio
async def test_the_slug_is_what_the_agent_builds_a_button_from(
    api, db, restaurant, menu
):
    """`item:{slug}` is the reply id, so the slug is load-bearing, not cosmetic."""
    await place(db, restaurant, [(menu["chicken_biryani"], 2)])

    body = await fetch(api, restaurant.slug)

    assert body["items"][0]["slug"] == "chicken_biryani"


@pytest.mark.asyncio
async def test_the_price_is_todays_not_the_one_on_the_old_bill(
    api, db, restaurant, menu
):
    """The snapshot on `OrderItem` is what the diner paid last time.

    A list they are about to order from has to quote what it costs now.
    """
    await place(db, restaurant, [(menu["coke"], 3)])
    menu["coke"].price_paise = 5500
    await db.commit()

    body = await fetch(api, restaurant.slug)

    assert body["items"][0]["price_paise"] == 5500


# -------------------------------------------------------------------- limits


@pytest.mark.asyncio
async def test_limit_is_capped_at_whatsapps_list_size(api, restaurant, menu):
    """`send_list` truncates past ten silently, so this refuses loudly instead."""
    r = await api.get(
        "/api/diner/popular",
        headers=AUTH,
        params={"restaurant_slug": restaurant.slug, "limit": 25},
    )
    assert r.status_code == 422


@pytest.mark.asyncio
async def test_limit_is_honoured(api, db, restaurant, menu):
    for slug in ("coke", "butter_naan", "paneer_tikka", "gulab_jamun"):
        await place(db, restaurant, [(menu[slug], 1)])

    body = await fetch(api, restaurant.slug, limit=2)

    assert len(body["items"]) == 2


# ---------------------------------------------------------------------- auth


@pytest.mark.asyncio
async def test_the_agent_key_is_required(api, restaurant, menu):
    r = await api.get(
        "/api/diner/popular", params={"restaurant_slug": restaurant.slug}
    )
    assert r.status_code == 401


@pytest.mark.asyncio
async def test_an_unknown_restaurant_is_404(api):
    r = await api.get(
        "/api/diner/popular", headers=AUTH, params={"restaurant_slug": "nope"}
    )
    assert r.status_code == 404
