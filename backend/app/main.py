"""NOKVO Dine — FastAPI backend.

Run from backend/:
    .venv/bin/uvicorn app.main:app --reload --port 8000
"""

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.api import (
    admin,
    flows,
    analytics,
    auth,
    delivery,
    discovery,
    diner,
    history,
    menu,
    orders,
    self_delivery,
    support,
    wallet,
    webhooks,
    whatsapp,
)
from app.core.config import settings
from app.core.db import SessionLocal
from app.events.publisher import build_publisher
from app.events.relay import OutboxRelay
from app.messaging.notifier import Notifier
from app.catalog.syncer import CatalogSyncer
from app.delivery.dispatcher import DeliveryDispatcher
from app.self_delivery.notify import RiderNotifier
from app.wallet.warn import WalletWarner
from app.onboarding.reconciler import OnboardingReconciler
from app.orders.sla import SLASweeper
from app.taste.extract import PreferenceExtractor
from app.taste.projector import PreferenceProjector
from app.chat.api import router as chat_api
from app.router.api import router as router_api

log = logging.getLogger("nokvo")


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncIterator[None]:
    if settings.secret_key_is_ephemeral:
        log.warning(
            "SECRET_KEY is unset — using a per-process key. Sessions will not "
            "survive a restart. Set SECRET_KEY outside local development."
        )
    # Schema is Alembic's job: `alembic upgrade head`. The app never creates
    # tables on boot.

    # The outbox relay drains order events to Event Hubs. It lives in this
    # process for now because it shares nothing with the request path except
    # the database, so moving it to its own deployment later is a config change.
    #
    # With no connection string configured this is a LogPublisher: events are
    # logged, orders still work. Publishing is a consequence of the database
    # write, never a precondition for it, so it must degrade on its own.
    publisher = build_publisher(settings.event_hubs_connection_string)
    relay = OutboxRelay(SessionLocal, publisher, topic=settings.event_hubs_topic)
    app.state.relay = relay
    try:
        await relay.start()
    except Exception:  # noqa: BLE001
        # A broker that will not connect must not stop the API from booting —
        # that would take ordering down to protect a downstream feature.
        log.exception("outbox relay failed to start; events will queue in Postgres")

    # The preference projector folds taste signals into the graph. Same shape
    # as the relay and for the same reason: a signal is a consequence of a
    # state change, not a precondition for it, so it drains off the request
    # path where nobody is waiting for it.
    #
    # Started even when `taste_graph_enabled` is False. The flag governs
    # READING — whether a diner ever sees a personalised reply — and the graph
    # is meant to fill up behind it, so that switching the feature on later
    # finds real data rather than an empty table.
    projector = PreferenceProjector(SessionLocal, PreferenceExtractor())
    app.state.taste_projector = projector
    try:
        await projector.start()
    except Exception:  # noqa: BLE001
        log.exception("preference projector failed to start; signals will queue")

    # The diner's messages. Driven from Postgres rather than from the event
    # stream on purpose — see `app/models/notification.py`: a customer-facing
    # message must not stop flowing because a broker is unreachable, and on
    # 2026-08-19 exactly that happened for hours.
    notifier = Notifier(SessionLocal)
    app.state.notifier = notifier
    try:
        await notifier.start()
    except Exception:  # noqa: BLE001
        log.exception("notifier failed to start; messages will queue in Postgres")

    # Nothing rots silently. Warns at SLA half-time and auto-cancels orders the
    # restaurant never acknowledged — see `app/orders/sla.py` for the four
    # guards that make a destructive timer safe enough to run unattended.
    sweeper = SLASweeper(SessionLocal)
    app.state.sla_sweeper = sweeper
    try:
        await sweeper.start()
    except Exception:  # noqa: BLE001
        log.exception("SLA sweeper failed to start; orders will not be swept")

    # Onboarding progress. The fourth loop of this shape, and the only one that
    # polls an external system rather than draining a queue — Gupshup documents
    # no webhook that fires when embedded signup finishes, so an account
    # reaches `live` because this asked or it never reaches it at all.
    #
    # Started unconditionally. With no partner credentials configured every
    # tick finds no rows to poll, which costs nothing; making the loop
    # conditional would mean a deployment that gained credentials later still
    # onboarded nobody until it was restarted.
    reconciler = OnboardingReconciler(SessionLocal)
    app.state.onboarding_reconciler = reconciler
    try:
        await reconciler.start()
    except Exception:  # noqa: BLE001
        log.exception("onboarding reconciler failed to start; signups will stall")

    # Menu -> Meta catalog. The fifth loop of this shape, and the one with the
    # loosest deadline: a dish appearing in the catalog a minute after it was
    # saved is fine, and Meta's limit is 100 catalog batch calls per hour, so a
    # tighter loop would buy nothing.
    #
    # A restaurant with no catalog connected is simply never a candidate, which
    # is why this starts unconditionally.
    catalog_syncer = CatalogSyncer(SessionLocal)
    app.state.catalog_syncer = catalog_syncer
    try:
        await catalog_syncer.start()
    except Exception:  # noqa: BLE001
        log.exception("catalog syncer failed to start; catalogs will drift")

    # Orders -> couriers. The sixth loop of this shape, and the second that
    # WRITES ORDERS — a courier's pickup advances an order to
    # `out_for_delivery` through `set_status`, so it stops first alongside the
    # sweeper.
    #
    # Started unconditionally, like the syncer: a restaurant with no courier
    # account is never a candidate, and `set_status` does not even write a
    # `pending` row for one, so on today's data every tick finds nothing and
    # costs nothing.
    dispatcher = DeliveryDispatcher(SessionLocal)
    app.state.delivery_dispatcher = dispatcher
    try:
        await dispatcher.start()
    except Exception:  # noqa: BLE001
        log.exception("delivery dispatcher failed to start; nothing will be booked")

    # Ready orders -> the restaurant's OWN rider. The seventh loop of this
    # shape, and it does NOT write orders — it only hands a link over, so it
    # stops after the two that do.
    #
    # Started unconditionally, like the two above: a restaurant that is not on
    # self-delivery never gets a run written for it, so on today's data every
    # tick finds nothing. It logs once per tick and sends nothing at all while
    # `SELF_DELIVERY_TEMPLATE` is unset, which is the honest state of the
    # deployment rather than a fault.
    rider_notifier = RiderNotifier(SessionLocal)
    app.state.rider_notifier = rider_notifier
    try:
        await rider_notifier.start()
    except Exception:  # noqa: BLE001
        log.exception("rider notifier failed to start; no rider will get a link")

    # Low delivery wallets -> the restaurant's owner. The eighth loop of this
    # shape, and the slowest: a wallet crossing the threshold is not urgent to
    # the minute, and it sends nothing at all while `WALLET_LOW_TEMPLATE` is
    # unset — the console banner is what warns them meanwhile.
    wallet_warner = WalletWarner(SessionLocal)
    app.state.wallet_warner = wallet_warner
    try:
        await wallet_warner.start()
    except Exception:  # noqa: BLE001
        log.exception("wallet warner failed to start; low wallets go unannounced")

    try:
        yield
    finally:
        await wallet_warner.stop()
        await rider_notifier.stop()
        # Reverse start order, and the two loops that WRITE ORDERS first: the
        # dispatcher (a pickup advances an order) and the sweeper. Stopping
        # them before the notifier means no message is queued with nothing left
        # running to send it.
        await dispatcher.stop()
        await catalog_syncer.stop()
        await reconciler.stop()
        await sweeper.stop()
        await notifier.stop()
        await projector.stop()
        await relay.stop()


app = FastAPI(title="NOKVO Dine", version="0.1.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,  # required for the session cookie
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(menu.router)
app.include_router(orders.router)
app.include_router(analytics.router)
app.include_router(diner.router)
app.include_router(discovery.router)
app.include_router(whatsapp.router)
app.include_router(webhooks.router)
# The data-exchange endpoint for the order tracker — the one Flow that is live
# rather than baked at send time. Authenticated by a path token and by being
# unable to decrypt anything else.
app.include_router(flows.router)
app.include_router(delivery.router)
# Public and unauthenticated: a rider holds a link, not a session. Registered
# beside the courier webhook because both are reached by a token in the path.
app.include_router(self_delivery.router)
# The restaurant's own wallet, tenant-scoped; and Razorpay's webhook, which is
# authenticated by a path token and a body signature rather than a session.
# The diner's own order history and its documents. Public and
# unauthenticated, authenticated by a signed token in the path — the
# widest such token in the system; see `app/api/history.py`.
app.include_router(history.router)
app.include_router(support.router)
app.include_router(wallet.router)
app.include_router(wallet.hooks)
app.include_router(router_api)
app.include_router(chat_api)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}
