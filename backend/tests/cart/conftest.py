"""Database fixtures for the cart suite.

The rest of the test suite is deliberately offline with no database at all
(see `tests/conftest.py`). Cart logic cannot be tested honestly that way — the
whole point of the layer is that Postgres, not application memory, is
authoritative — so these tests get a real database engine, just a local one.

SQLite in memory, not Postgres, for the unit and resolver suites: the offline
property is worth keeping, and every construct the cart models use compiles on
both. What SQLite cannot do is checked against the real thing separately —
`tests/cart/test_postgres_constraints.py` runs the same invariants against Azure
Postgres and skips without `DATABASE_URL`.

`exemplar_vectors` is excluded from `create_all` because pgvector's `VECTOR` has
no SQLite compilation. That is the only table left out, and nothing here touches
it.
"""

from __future__ import annotations

import pytest_asyncio
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.core.db import Base
from app.models.cart import Cart, CartItem  # noqa: F401  (register mappers)
from app.models.diner import Diner  # noqa: F401
from app.models.menu_option import MenuOption, MenuOptionGroup  # noqa: F401
from app.models.inventory import InventoryMovement  # noqa: F401
from app.models.menu import MenuCategory, MenuItem
from app.models.messaging import (  # noqa: F401
    BotSentMessage,
    DinerSession,
    ProcessedMessage,
)
from app.models.address import DinerAddress  # noqa: F401
from app.models.delivery import (  # noqa: F401
    CourierAccount,
    CourierStat,
    Delivery,
)
from app.models.order import Order, OrderItem  # noqa: F401
from app.models.outbox import OrderEventLog, OutboxEvent  # noqa: F401
from app.models.restaurant import Restaurant
from app.models.audit import AdminAuditEvent  # noqa: F401
from app.models.document import RestaurantDocument  # noqa: F401
from app.models.notification import Notification  # noqa: F401
from app.models.taste import (  # noqa: F401
    DinerTasteEdge,
    MenuItemTasteEdge,
    PreferenceSignal,
    TasteNode,
)

_TABLES = [
    Base.metadata.tables[name]
    for name in (
        "restaurants",
        "menu_categories",
        "menu_items",
        "menu_option_groups",
        "menu_options",
        # ⚠️ `place_order` APPENDS TO THIS IN THE SAME TRANSACTION AS THE ORDER,
        # for every dish whose portions are counted. Omitting it would make an
        # order fail on a missing table rather than on anything under test —
        # the same rule as `preference_signals` and `notifications` below.
        "inventory_movements",
        "carts",
        # ⚠️ A DEPENDENCY OF EVERY CART OPERATION SINCE §190, not only of the
        # dine-in tests. `CartService.get_cart` asks `seated_at` whether this
        # diner is at a table before it decides which cart is theirs, so these
        # two are read on every add, every removal and every placement — a
        # missing one is "no such table" on the whole cart suite.
        "restaurant_tables",
        "table_sittings",
        "table_sitting_members",
        "cart_items",
        "processed_messages",
        "inbound_messages",
        "bot_sent_messages",
        "diner_sessions",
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
        # ⚠️ `set_status` READS THIS ON EVERY CANCELLATION and on every move
        # into `ready`, because a self-delivery order may have a rider holding
        # a live link that has to be revoked in the same transaction. Omitting
        # it makes the cancel path fail on a missing table rather than on
        # anything the code under test got wrong.
        "delivery_partners",
        "delivery_runs",
        # Only the self-delivery suite writes these, but `delivery_runs` has a
        # foreign key from them, so the two are created together.
        "delivery_pings",
        # The diner's tracking page reads it on every poll.
        "order_feedback",
        # `_queue_delivery` reads the wallet on every accepted order, to decide
        # whether a courier may be booked at all.
        "delivery_wallets",
        "delivery_wallet_entries",
        "wallet_topups",
        # Diners' complaints about this restaurant. Counted by the delete
        # route, and read on every discovery search as a ranking input.
        "support_tickets",
        # ⚠️ `set_status` ISSUES A TAX INVOICE IN THE SAME TRANSACTION that
        # completes an order, so omitting these makes completion fail on a
        # missing table rather than on anything under test. Written for a
        # registered supplier only; an unregistered one still touches the
        # `invoices` SELECT that decides so.
        "invoices",
        "invoice_lines",
        # ⚠️ READ BEFORE THE CASCADE BY ANYTHING THAT DELETES A RESTAURANT.
        # The rows naming these KYC files are destroyed with the tenant, so the
        # object keys have to be collected first or the documents survive in
        # Spaces with nothing referencing them — "an orphaned business PAN is
        # somebody's identity document that nobody can find to delete".
        # `app/billing/cancellation.py` does this on a timer.
        "restaurant_documents",
        # ⚠️ CHECKED AT STARTUP, BEFORE ANY LOOP RUNS. One row naming the
        # environment this database serves; see `app/core/deployment.py`.
        "deployment",
        # Written after every model call. `restaurant_id` is ON DELETE SET
        # NULL, so it is created alongside `restaurants` rather than after it.
        "llm_calls",
        # The notifier checks it on every `order_preparing` send, to decide
        # whether this tenant has a tracker flow to send instead of plain text.
        "whatsapp_accounts",
        # ⚠️ `app/diagnose.py:_bot` ASKS WHO LAST FLIPPED THE BOT SWITCH, and
        # the answer to "why was it silent" is half missing without it — the
        # audit trail is what proved the switch had been ON for four of the
        # five messages it was blamed for. The diagnostic reads this table on
        # every run, so any suite that exercises it needs the table to exist.
        "admin_audit_log",
        "outbox_events",
        "order_event_log",
        # `place_order` now enqueues a taste signal in the SAME transaction as
        # the order and its outbox row. That is deliberate — a signal must be
        # durable exactly when the order it describes is — so the order path
        # genuinely depends on this table and the fixture has to create it.
        # Leaving it out would make every order test fail on a missing table
        # rather than on anything it was written to check.
        "preference_signals",
        # `set_status` queues the diner's message in the same
        # transaction as the status change, so the order path
        # depends on this table exactly as it depends on the outbox.
        "notifications",
        # And, since the delivery router, `set_status` also asks whether this
        # restaurant has a courier and writes a `pending` dispatch row — again
        # in the same transaction. The console's order query eager-loads the
        # deliveries beside it. Same rule as everything above: the order path
        # genuinely depends on these, so the fixture creates them rather than
        # failing on a missing table.
        "courier_accounts",
        "deliveries",
        "courier_stats",
        # Staff accounts and their second factors. The order path never reads
        # them, but `tests/security/` reuses this fixture and MFA is
        # meaningless without a `users` row to hang a credential off.
        "users",
        "mfa_credentials",
        "mfa_recovery_codes",
        # `app/discovery/market.py` reads a restaurant's subscription on every
        # search, to decide whether it bought a promoted placement.
        "subscriptions",
        # The billing state machine and `BillingReconciler` both read the
        # charge ledger on every call, and `app/billing/golive.py` reads it to
        # decide whether a kitchen may open at all. Omitting it makes those
        # fail on a missing table rather than on anything under test.
        "subscription_charges",
        # ⚠️ `app/billing/golive.py` READS THIS ON EVERY GATE CHECK, and the
        # gate runs whenever a charge captures. Omitting it makes a successful
        # payment fail on a missing table rather than on anything under test.
        "terms_acceptances",
        # STOP and FORGET ME both write here on the ordering path, so it is a
        # dependency of the inbound handler and not only of its own tests.
        "diner_marketing_consent",
        # The per-restaurant approval status of each marketing shape.
        "marketing_templates",
        "campaigns",
        "campaign_recipients",
        # ⚠️ AND FORGET ME READS THESE TWO BEFORE IT WRITES ANYTHING.
        # `taste/consent.py:forget` loads the `Diner` row and deletes its edges,
        # and that call is made from `webhooks.py:handle_inbound` — so they are
        # dependencies of the ORDERING path, not just of `tests/taste/`. The
        # cart suite simply never exercised erasure until marketing needed it
        # to, which is why they were absent rather than deliberately excluded.
        "diners",
        "diner_taste_edges",
        # ⚠️ THE EDGE TABLES POINT AT `taste_nodes`, so a CASCADE that deletes a
        # restaurant reaches them and SQLite refuses on the missing referent.
        # Anything that deletes a whole tenant needs the taste graph present
        # even when it never writes a single edge — `app/billing/cancellation.py`
        # purges one on a timer.
        "taste_nodes",
        "menu_item_taste_edges",
    )
]


@pytest_asyncio.fixture
async def sessions():
    """A session FACTORY over one in-memory database.

    Exposed separately from `db` because the background loops — `OutboxRelay`,
    `PreferenceProjector`, `SLASweeper`, `Notifier` — all take a factory rather
    than a session: each tick opens its own transaction, which is the whole
    point of `FOR UPDATE SKIP LOCKED`. `db` below shares this engine, so a test
    can seed through the session and then drive a loop that sees the same rows.

    An in-memory SQLite database belongs to one connection, so the engine is
    given a StaticPool — without it each new session gets a fresh, empty
    database and the loops find nothing.
    """
    from sqlalchemy import event
    from sqlalchemy.pool import StaticPool

    engine = create_async_engine(
        "sqlite+aiosqlite:///:memory:",
        connect_args={"check_same_thread": False},
        poolclass=StaticPool,
    )

    # SQLite does not enforce foreign keys, or therefore ON DELETE RESTRICT,
    # unless asked per connection. Without this the ownership tests would pass
    # for the wrong reason.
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


@pytest_asyncio.fixture
async def restaurant(db: AsyncSession) -> Restaurant:
    """A tenant with the demo's real economics, so totals tests mean something.

    Values mirror `menu.json`: 5% tax, ₹39 delivery, ₹200 minimum.
    """
    r = Restaurant(
        slug="rest_test_001",
        name="Test Kitchen",
        delivery_fee_paise=3900,
        # ⚠️ SET ALONGSIDE `delivery_fee_paise` SINCE README §145, because that
        # is now the shape of every real row: `self_delivery` defaults true and
        # every restaurant carries its own food. A fixture without it is a
        # restaurant delivering free of charge — `app/cart/service.py` reads
        # NULL as 0 — which quietly zeroes the delivery line in every totals
        # test here.
        #
        # ⚠️ AND IT IS PER KILOMETRE SINCE README §146, WHICH IS WHY THE CART
        # TESTS BELOW EXPECT NO DELIVERY LINE AT ALL. A cart has no address, so
        # there is no distance and no charge yet; the charge appears when an
        # order is placed to somewhere. ₹10/km is the cap — `delivery_fee_paise`
        # stays ₹39 because the courier tests in this directory still bill it.
        self_delivery_per_km_paise=1000,
        min_order_paise=20000,
        tax_rate=0.05,
        prep_time_minutes=25,
    )
    db.add(r)
    await db.commit()
    await db.refresh(r)
    return r


@pytest_asyncio.fixture
async def other_restaurant(db: AsyncSession) -> Restaurant:
    """A second tenant. Every ownership test needs somewhere to leak *to*."""
    r = Restaurant(slug="rest_test_002", name="Other Kitchen", tax_rate=0.05)
    db.add(r)
    await db.commit()
    await db.refresh(r)
    return r


@pytest_asyncio.fixture
async def menu(db: AsyncSession, restaurant: Restaurant) -> dict[str, MenuItem]:
    """A small menu chosen for the resolver tests.

    Two biryanis on purpose: "remove biryani" must be ambiguous, and that is
    only testable if more than one item matches the word.
    """
    category = MenuCategory(restaurant_id=restaurant.id, slug="mains", title="Mains")
    db.add(category)
    await db.commit()
    await db.refresh(category)

    spec = [
        ("chicken_biryani", "Chicken Biryani", 32000, ["spice"]),
        ("mutton_biryani", "Mutton Biryani", 38000, ["spice"]),
        ("paneer_tikka", "Paneer Tikka", 28000, ["spice"]),
        ("butter_naan", "Butter Naan", 6000, []),
        ("gulab_jamun", "Gulab Jamun", 9000, []),
        ("coke", "Coke", 4000, []),
    ]
    items: dict[str, MenuItem] = {}
    for slug, name, price, customizable in spec:
        item = MenuItem(
            category_id=category.id,
            restaurant_id=restaurant.id,
            slug=slug,
            name=name,
            price_paise=price,
            customizable=customizable,
            available=True,
        )
        db.add(item)
        items[slug] = item
    await db.commit()
    for item in items.values():
        await db.refresh(item)
    return items


@pytest_asyncio.fixture
async def other_menu(
    db: AsyncSession, other_restaurant: Restaurant
) -> dict[str, MenuItem]:
    category = MenuCategory(
        restaurant_id=other_restaurant.id, slug="mains", title="Mains"
    )
    db.add(category)
    await db.commit()
    await db.refresh(category)
    item = MenuItem(
        category_id=category.id,
        restaurant_id=other_restaurant.id,
        slug="chicken_biryani",
        name="Chicken Biryani",
        price_paise=99900,
        available=True,
    )
    db.add(item)
    await db.commit()
    await db.refresh(item)
    return {"chicken_biryani": item}


DINER = "919876543210"
OTHER_DINER = "919000000001"


# ------------------------------------------------------------ two "replicas"
# The in-memory fixture above gives each connection its own private database,
# which cannot express "two containers, one Postgres". These give a real shared
# database file so two independent sessions contend for the same rows — the
# property the idempotency guard exists to provide.


@pytest_asyncio.fixture
async def sqlite_file_db(tmp_path):
    from sqlalchemy import event

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path/'replicas.db'}")

    @event.listens_for(engine.sync_engine, "connect")
    def _fk_on(dbapi_connection, _record):  # noqa: ANN001
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        # Without WAL, two concurrent writers on one file deadlock rather than
        # serialise, and the race test would fail for the wrong reason.
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.close()

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all, tables=_TABLES)

    factory = async_sessionmaker(
        engine, class_=AsyncSession, expire_on_commit=False, autoflush=False
    )
    yield engine, factory
    await engine.dispose()


@pytest_asyncio.fixture
async def restaurant_in(sqlite_file_db) -> int:
    _, factory = sqlite_file_db
    async with factory() as session:
        r = Restaurant(
            slug="rest_replica_001",
            name="Replica Kitchen",
            delivery_fee_paise=3900,
            self_delivery_per_km_paise=1000,
            min_order_paise=20000,
            tax_rate=0.05,
        )
        session.add(r)
        await session.commit()
        await session.refresh(r)
        return r.id


@pytest_asyncio.fixture
async def menu_in(sqlite_file_db, restaurant_in) -> dict[str, int]:
    _, factory = sqlite_file_db
    async with factory() as session:
        category = MenuCategory(
            restaurant_id=restaurant_in, slug="mains", title="Mains"
        )
        session.add(category)
        await session.commit()
        await session.refresh(category)

        item = MenuItem(
            category_id=category.id,
            restaurant_id=restaurant_in,
            slug="chicken_biryani",
            name="Chicken Biryani",
            price_paise=32000,
            available=True,
        )
        session.add(item)
        await session.commit()
        await session.refresh(item)
        return {"chicken_biryani": item.id}
