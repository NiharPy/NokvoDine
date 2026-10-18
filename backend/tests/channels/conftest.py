"""Fixtures for the provider-seam tests.

`whatsapp_api.py` lives at the REPO ROOT, not under `backend/`, because it is
part of the stdlib-only demo path that README §5/§6 keep frozen until App
Review clears. The parity test uses it as the oracle for the ported payload
builders, so the root has to be importable from here.

The database fixtures are local rather than imported from `tests/cart` because
this suite needs `whatsapp_accounts`, which that suite's table list does not
create. Same shape and same reasoning otherwise: SQLite in memory on a
StaticPool, foreign keys switched on so ownership tests fail for the right
reason.
"""

from __future__ import annotations

import sys
from pathlib import Path

import httpx
import pytest
import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

REPO_ROOT = Path(__file__).resolve().parents[3]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from app.channels.base import Channel, SendError  # noqa: E402
from app.core.db import Base  # noqa: E402
from app.models.messaging import (  # noqa: E402
    BotSentMessage,  # noqa: F401
    DinerSession,
    ProcessedMessage,  # noqa: F401
)
from app.models.menu import MenuCategory, MenuItem  # noqa: E402,F401
from app.models.notification import Notification  # noqa: E402,F401
from app.models.message_usage import MessageUsage  # noqa: E402,F401
from app.models.login_code import LoginCode  # noqa: E402,F401
from app.models.address import DinerAddress  # noqa: E402,F401
from app.models.order import Order, OrderItem  # noqa: E402,F401
from app.models.restaurant import Restaurant  # noqa: E402
from app.models.whatsapp import (  # noqa: E402
    ChannelProvider,
    ConnectionStatus,
    OnboardingMethod,
    WhatsAppAccount,
    WhatsAppAccountEvent,  # noqa: F401
)

_TABLES = [
    Base.metadata.tables[name]
    for name in (
        "restaurants",
        "whatsapp_accounts",
        "whatsapp_account_events",
        # ⚠️ `OnboardingReconciler.drain_once` SWEEPS FOR ABANDONED RESTAURANTS
        # ON EVERY TICK (§124), and that pass joins `subscriptions` to find the
        # ones that never paid. The reconciler tests here drive `drain_once`
        # directly, so omitting these makes every one of them fail on a missing
        # table rather than on the polling behaviour under test.
        "subscriptions",
        "subscription_charges",
        "processed_messages",
        # `diner_sessions.last_added_menu_item_id` / `last_referenced_menu
        # _item_id` are FKs to these. SQLite with `PRAGMA foreign_keys=ON`
        # refuses ANY insert into a table with an FK to a table that does not
        # exist yet, even when the FK column itself is NULL — so a bare
        # `DinerSession` insert fails here without them, not just one that
        # actually points at a menu item.
        "menu_categories",
        "menu_items",
        # The bot-pause ledger — recognising an echo of our own send so it is
        # never mistaken for the owner replying by hand. See
        # `app/messaging/gate.py`.
        "bot_sent_messages",
        # `CartFlow.offer` reads the diner's cart to decide whether a flow
        # fits, so the fallback-reason tests need these.
        "carts",
        # Read by `CartService.get_cart` on every call (§190) — see
        # `tests/cart/conftest.py` for why these are cart dependencies.
        "restaurant_tables",
        "table_sittings",
        "table_sitting_members",
        "cart_items",
        "notifications",
        # Read before the router on every inbound text, to decide whether the
        # message is a delivery address rather than a question.
        "diner_sessions",
        # The migration preflight refuses while a kitchen still has orders in
        # it, so that check needs a real table to count. `orders` carries a
        # foreign key to `diner_addresses`, so the two are created together.
        "diner_addresses",
        "orders",
        # ⚠️ `settlements._owed` JOINS THESE ON EVERY "WHAT DO WE OWE" QUERY.
        # `split_at` is stamped when a payout SUCCEEDS, so a queued batch is the
        # only thing keeping its orders out of the owed report — the exclusion
        # reads `payout_items.live`, which means any suite that touches orders
        # needs the tables to exist even when it never writes one.
        "payouts",
        "payout_items",
        "order_items",
        # The message-type tracker's ledger, written by
        # `app/messaging/usage.py` on every delivery status.
        "whatsapp_message_usage",
        # `handle_statuses` asks whether each status belongs to a sign-in code
        # before it does anything else, so the table is a dependency of the
        # handler rather than only of its own tests.
        "login_codes",
        # The durable inbound queue. `python -m app.diagnose voice` reads it to
        # answer what happened to every voice note, which is the only way to
        # see that from off the droplet — see `test_diagnose_voice`.
        "inbound_messages",
    )
]


@pytest.fixture
def legacy_api(monkeypatch):
    """The root `whatsapp_api` module with its network call replaced by a capture.

    Returns a (module, sent) pair where `sent` accumulates the payloads the
    module WOULD have POSTed. Patching `_post` rather than `urlopen` means
    `_config()` never runs, so the fixture needs no credentials in the
    environment — which is the point: this is a payload test, not a send test.
    """
    import whatsapp_api

    sent: list[dict] = []
    monkeypatch.setattr(whatsapp_api, "_post", lambda payload: sent.append(payload))
    return whatsapp_api, sent


# ------------------------------------------------------------------- database


@pytest_asyncio.fixture
async def sessions():
    from sqlalchemy import event
    from sqlalchemy.pool import StaticPool

    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    @event.listens_for(engine.sync_engine, "connect")
    def _fk_on(dbapi_connection, _record):  # noqa: ANN001
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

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


@pytest_asyncio.fixture(autouse=True)
async def _clear_caches():
    """Tenant resolution and channel lookup are both cached for 60s.

    Autouse because a cached row from a previous test is a cross-test leak that
    looks exactly like the bug these tests exist to catch.
    """
    from app.channels import registry, routing

    routing.invalidate()
    registry.invalidate()
    yield
    routing.invalidate()
    registry.invalidate()


@pytest_asyncio.fixture
async def restaurant(db: AsyncSession) -> Restaurant:
    r = Restaurant(slug="spice_route", name="Spice Route Kitchen", tax_rate=0.05)
    db.add(r)
    await db.commit()
    await db.refresh(r)
    return r


@pytest_asyncio.fixture
async def other_restaurant(db: AsyncSession) -> Restaurant:
    """A second tenant. Every ownership test needs somewhere to leak *to*."""
    r = Restaurant(slug="pizza_cartel", name="Pizza Cartel", tax_rate=0.05)
    db.add(r)
    await db.commit()
    await db.refresh(r)
    return r


@pytest.fixture
def crypto_key(monkeypatch):
    from app.core import crypto
    from app.core.config import settings

    monkeypatch.setattr(settings, "whatsapp_credentials_key", crypto.generate_key())
    crypto.reset_cache()
    yield
    crypto.reset_cache()


@pytest_asyncio.fixture
async def make_account(db: AsyncSession, crypto_key):
    """Build a `whatsapp_accounts` row, live and sendable by default."""
    from app.core import crypto

    async def _make(
        restaurant: Restaurant,
        *,
        provider: ChannelProvider = ChannelProvider.gupshup,
        status: ConnectionStatus = ConnectionStatus.live,
        phone_number_id: str | None = None,
        app_token: str = "gs-app-token",
        access_token: str = "meta-access-token",
        provider_app_id: str | None = "gs-app-1",
        onboarding_method: OnboardingMethod = OnboardingMethod.embedded_signup,
        meta_business_id: str | None = "meta-biz-1",
        waba_id: str | None = "waba-1",
        credentials: bool = True,
    ) -> WhatsAppAccount:
        account = WhatsAppAccount(
            restaurant_id=restaurant.id,
            provider=provider,
            onboarding_method=onboarding_method,
            status=status,
            meta_business_id=meta_business_id,
            waba_id=waba_id,
            phone_number_id=phone_number_id or f"pnid-{restaurant.id}",
            provider_app_id=provider_app_id,
            credentials_encrypted=(
                crypto.encrypt_json(
                    {"app_token": app_token, "access_token": access_token}
                )
                if credentials
                else None
            ),
        )
        db.add(account)
        await db.commit()
        await db.refresh(account)
        return account

    return _make


# ----------------------------------------------------------------- fake HTTP


@pytest.fixture
def http(monkeypatch):
    """Route every httpx.AsyncClient through a handler this test controls.

    The channels build their own client per call (short-lived, no shared pool),
    so patching the class is what reaches them. `httpx.MockTransport` is used
    rather than a hand-rolled stub so request construction — headers, form
    encoding, URL building — is genuinely exercised rather than asserted
    against a mock's recorded arguments.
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


# ---------------------------------------------------------------- fake channel


class FakeChannel(Channel):
    """A `Channel` that records instead of sending.

    ONE fake, not five. This replaces the ad-hoc recorders that had grown up
    independently in `tests/catalog/test_webhook_order.py`,
    `tests/channels/test_notifier_per_tenant.py` and two anonymous classes
    inside `tests/channels/test_webhooks.py` — four hand-written stubs of the
    same three-method interface, each subtly different and none of them
    actually subclassing `Channel`, so none of them would notice if the ABC
    grew a method.

    Subclassing is the point: add a member to `Channel` and every test using
    this fails loudly at construction rather than quietly exercising an
    interface that no longer exists. Same reasoning as
    `FakeProvider(OnboardingProvider)` in `test_onboarding.py`.

    For wire-format assertions use the `http` fixture instead — that exercises
    the real channel against a mock transport, which is a different and
    complementary claim: this one is about what the CALLER sent, that one is
    about what goes on the socket.
    """

    name = "fake"

    def __init__(
        self,
        *,
        configured: bool = True,
        fail_with: SendError | None = None,
        prefix: str = "wamid.fake",
    ) -> None:
        self._configured = configured
        self._fail_with = fail_with
        self._prefix = prefix
        self.sent: list[dict] = []
        self.read: list[str] = []

    @property
    def configured(self) -> bool:
        return self._configured

    async def send(self, payload: dict) -> str:
        if self._fail_with is not None:
            raise self._fail_with
        self.sent.append(payload)
        # A DISTINCT id per send, because a real channel returns one and
        # `Notification.provider_message_id` stores it. A fake handing back a
        # constant lets "every row got its own id" pass while being false.
        return f"{self._prefix}{len(self.sent)}"

    async def mark_read(self, message_id: str) -> None:
        self.read.append(message_id)

    # ------------------------------------------------------------- assertions
    #
    # Reading a recorded payload means walking Meta's envelope, and every test
    # that did it inline got it slightly wrong at least once.

    def texts(self) -> list[str]:
        """Every body text sent, in order."""
        return [
            p["text"]["body"]
            for p in self.sent
            if p.get("type") == "text" and "text" in p
        ]

    def recipients(self) -> list[str]:
        return [p.get("to", "") for p in self.sent]

    @property
    def last(self) -> dict:
        return self.sent[-1]


@pytest.fixture
def fake_channel() -> FakeChannel:
    return FakeChannel()


@pytest.fixture(autouse=True)
def _sends_are_not_blocked_here(monkeypatch):
    """Let this suite actually reach the wire.

    ⚠️ THE OUTBOUND GUARD IS REAL AND IS NOT WHAT THIS SUITE TESTS. A
    non-production process may only message `DEV_ALLOWED_RECIPIENTS`
    (`app/channels/base.py:blocked_recipient`), and the test suite runs as
    `development` — so without this every send test would assert against a
    message that was correctly never sent, and would pass for the wrong reason
    the day the payload broke.

    The guard has its own tests in `tests/deployment/test_environment.py`,
    including that production never consults the allow-list. Here the subject is
    the wire format and the error mapping, so the guard is stood down
    explicitly rather than worked around at each call site.
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "environment", "production")
