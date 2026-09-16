"""Fixtures for the delivery router.

Deliberately small: the router itself is pure and needs none of this. What needs
a database is the registry — tenancy, the enabled flag, and the circuit breaker
— and the fan-out that reads it.
"""

from __future__ import annotations

import secrets
from datetime import UTC, datetime

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.db import Base
from app.models.delivery import (  # noqa: F401  (register the mappers)
    CourierAccount,
    CourierProvider,
    CourierStat,
    Delivery,
    DeliveryStatus,
)
from app.models.notification import Notification  # noqa: F401
from app.models.order import Order, OrderItem, OrderStatus  # noqa: F401
from app.models.outbox import OutboxEvent  # noqa: F401
from app.models.restaurant import Restaurant

_TABLES = [
    Base.metadata.tables[name]
    for name in (
        "restaurants",
        "courier_accounts",
        "courier_stats",
        # `deliveries` has a foreign key to it, so the two are created together
        # even though nothing here writes an order.
        "orders",
        # ⚠️ `settlements._owed` JOINS THESE ON EVERY "WHAT DO WE OWE" QUERY.
        # `split_at` is stamped when a payout SUCCEEDS, so a queued batch is the
        # only thing keeping its orders out of the owed report — the exclusion
        # reads `payout_items.live`, which means any suite that touches orders
        # needs the tables to exist even when it never writes one.
        "payouts",
        "payout_items",
        "order_items",
        "deliveries",
        # ⚠️ `set_status` READS THIS ON EVERY CANCELLATION and on every move
        # into `ready`, because a self-delivery order may have a rider holding
        # a live link that has to be revoked in the same transaction. Omitting
        # it makes the cancel path fail on a missing table rather than on
        # anything the code under test got wrong.
        "delivery_partners",
        "delivery_runs",

        # A courier's pickup advances the order through `set_status`, which
        # writes an event and the diner's message in the same transaction.
        # Omitting these two makes that path fail on a missing table rather
        # than on anything the delivery code got wrong.
        # ⚠️ READ ON EVERY DISPATCH DECISION. Courier delivery is prepaid, so
        # both `_queue_delivery` and the dispatcher ask whether this restaurant
        # has a wallet and whether it can pay. Omitting the table makes those
        # paths fail on a missing table rather than on anything under test.
        "delivery_wallets",
        "delivery_wallet_entries",
        "wallet_topups",
        "outbox_events",
        "notifications",
    )
]


@pytest_asyncio.fixture
async def sessions():
    engine = create_async_engine("sqlite+aiosqlite:///:memory:", future=True)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=_TABLES)
    yield async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )
    await engine.dispose()


@pytest_asyncio.fixture
async def db(sessions) -> AsyncSession:
    async with sessions() as session:
        yield session


@pytest_asyncio.fixture
async def restaurant(db: AsyncSession) -> Restaurant:
    """A kitchen in Banjara Hills, so distances in tests are real ones."""
    row = Restaurant(
        slug="kitchen",
        name="Test Kitchen",
        latitude=17.4126,
        longitude=78.4392,
        prep_time_minutes=25,
    )
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


@pytest_asyncio.fixture
async def other_restaurant(db: AsyncSession) -> Restaurant:
    """A second tenant. Every ownership test needs somewhere to leak *to*."""
    row = Restaurant(slug="other", name="Other Kitchen")
    db.add(row)
    await db.commit()
    await db.refresh(row)
    return row


@pytest.fixture
def account(db):
    """An enabled courier account, ready to be tweaked per test."""

    async def _make(restaurant, *, provider=CourierProvider.fake, **kwargs):
        row = CourierAccount(
            restaurant_id=restaurant.id, provider=provider, enabled=True, **kwargs
        )
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return row

    return _make


@pytest_asyncio.fixture
async def order(db):
    """An accepted order with somewhere to go.

    `preparing` rather than `new`, because that is the state an order is in by
    the time a `deliveries` row exists — the row is written by the transition
    out of `new`, and a courier is booked for food someone agreed to cook.
    """

    async def _make(restaurant, **kwargs):
        fields = {
            "restaurant_id": restaurant.id,
            "code": f"ND{secrets.randbelow(900000) + 100000}",
            "diner_wa_id": "919000000001",
            "diner_name": "Test Diner",
            "status": OrderStatus.preparing,
            "subtotal_paise": 45_000,
            "tax_paise": 2_250,
            "delivery_paise": 3_000,
            "total_paise": 50_250,
            "delivery_address_text": "Flat 402, Banjara Hills",
            "delivery_lat": 17.4239,
            "delivery_lng": 78.4738,
            "accepted_at": datetime.now(UTC),
        }
        fields.update(kwargs)
        row = Order(**fields)
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return row

    return _make


@pytest_asyncio.fixture
async def delivery(db):
    """A `pending` delivery, the row the dispatcher wakes up to find."""

    async def _make(order_row, **kwargs):
        fields = {
            "order_id": order_row.id,
            "restaurant_id": order_row.restaurant_id,
            "status": DeliveryStatus.pending,
        }
        fields.update(kwargs)
        row = Delivery(**fields)
        db.add(row)
        await db.commit()
        await db.refresh(row)
        return row

    return _make


@pytest.fixture
def http(monkeypatch):
    """Route every httpx.AsyncClient through a handler this test controls.

    Lifted from `tests/channels/conftest.py:209` and for the same reason:
    `httpx.MockTransport` exercises real request construction — the form
    encoding of the OAuth exchange, the bearer header, the URL built from
    `customer_id` — rather than asserting against a mock's recorded arguments.
    A hand-rolled stub would have passed with the customer id in the wrong path
    segment.
    """

    class Recorder:
        def __init__(self) -> None:
            self.requests: list[httpx.Request] = []
            self.handler = lambda request: httpx.Response(200, json={})

        def respond(self, handler) -> None:
            self.handler = handler

        def json(self, status_code: int = 200, payload: dict | None = None) -> None:
            self.handler = lambda request: httpx.Response(
                status_code, json=payload or {}
            )

        @property
        def last(self) -> httpx.Request:
            return self.requests[-1]

    recorder = Recorder()
    real_client = httpx.AsyncClient

    def _factory(*args, **kwargs):
        def _handle(request: httpx.Request) -> httpx.Response:
            recorder.requests.append(request)
            return recorder.handler(request)

        kwargs["transport"] = httpx.MockTransport(_handle)
        return real_client(*args, **kwargs)

    monkeypatch.setattr(httpx, "AsyncClient", _factory)
    return recorder
