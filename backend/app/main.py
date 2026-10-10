"""NOKVO Dine — FastAPI backend.

Run from backend/:
    .venv/bin/uvicorn app.main:app --reload --port 8000
"""

import asyncio
import logging
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI, Response, status
from fastapi.middleware.cors import CORSMiddleware
from prometheus_client import CONTENT_TYPE_LATEST
from sqlalchemy import text

from app.api import (
    admin,
    flows,
    analytics,
    marketing,
    auth,
    courier,
    delivery,
    discovery,
    diner,
    feedback,
    history,
    legal,
    menu,
    orders,
    partners,
    pay,
    billing,
    documents,
    places,
    rider_app,
    self_delivery,
    hours,
    photos,
    pricing,
    settlement,
    subscription,
    tables,
    terms,
    ultra,
    support,
    wallet,
    webhooks,
    whatsapp,
)
from app.core.config import settings
from app.core.logging import configure_logging
from app.core.middleware import RequestContextMiddleware
from app.core import deployment, observability
from app.core.db import SessionLocal
from app.billing.cancellation import CancellationSweeper
from app.dine_in.sweeper import SittingSweeper
from app.payouts.loop import PayoutBuilder
from app.events.publisher import build_publisher
from app.events.relay import OutboxRelay
from app.messaging.notifier import Notifier
from app.catalog.syncer import CatalogSyncer
from app.delivery.dispatcher import DeliveryDispatcher
from app.delivery.wallet import PidgeWalletMonitor
from app.orders.owner_alert import OwnerAlerter
from app.self_delivery.invite import RiderInviter
from app.self_delivery.notify import RiderNotifier
from app.billing.reconciler import BillingReconciler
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
    # ⚠️ FIRST, BEFORE ANYTHING ELSE CAN LOG. Until this runs the 85 loggers in
    # this application inherit whatever uvicorn happened to configure, which
    # means unstructured, unredacted lines — and the warning immediately below
    # is one of them. See `app/core/logging.py`.
    configure_logging()
    if observability.init_sentry():
        log.info("sentry enabled (%s)", settings.sentry_environment)

    # ⚠️ BEFORE A SINGLE LOOP STARTS, AND BEFORE ANY OTHER I/O. Nine loops are
    # started below and two of them write orders — the SLA sweeper cancels, the
    # dispatcher books couriers. Checking after any of that has begun would be
    # checking after the damage. See `app/core/deployment.py`.
    try:
        # ⚠️ SETTINGS FIRST, AND IT NEEDS NO DATABASE. A production process with
        # unsigned webhooks switched on should not get as far as opening one.
        # Verified against the live droplet through `diagnose settings` BEFORE
        # this was wired in, because a fatal check shipped blind can refuse to
        # boot the deployment it exists to protect.
        deployment.check_settings()
        async with SessionLocal() as db:
            environment = await deployment.verify(db)
    except (deployment.WrongDeployment, deployment.UnsafeSettings) as exc:
        # ⚠️ PRINTED, NOT JUST LOGGED, AND TO stderr. This is the one message in
        # the system that has to be readable by somebody who has just made a
        # dangerous mistake and is staring at a terminal. Routing it through the
        # log pipeline made it a JSON-escaped traceback — which is exactly what
        # happened the first time this fired, and the message was unreadable.
        print(str(exc), file=sys.stderr, flush=True)
        raise
    log.info("running as '%s'", environment)
    from app.marketing.sender import CampaignSender
    from app.messaging.inbox import InboxWorker
    inbox = InboxWorker(SessionLocal)
    app.state.inbox = inbox
    await inbox.start()

    # ⚠️ THE BILLING PRE-FLIGHT MOVED AND BECAME FATAL, WHICH IS AN IMPROVEMENT.
    # There used to be a non-blocking Razorpay plan check here, non-blocking
    # because it made a NETWORK CALL and an application that refuses to boot on
    # somebody else's API takes ordering, WhatsApp and delivery down with it.
    #
    # PayU has no remote plan object, so the thing that check was really
    # guarding — a test credential in production, or a live one on a laptop —
    # is now answerable offline from `CASHFREE_MODE`. It is asserted in
    # `deployment.check_settings()` above, before a single loop starts, and it
    # refuses rather than logs. See §124 and `app/models/plan.py`.

    if settings.secret_key_is_ephemeral:
        # ⚠️ AND `/ready` REFUSES TO GO GREEN ON THIS. It was a warning when the
        # only casualty was a console session; it now signs the rider links, the
        # tracking links and §65's order-history links, so an ephemeral key
        # means every link this product hands out dies at the next restart and
        # verifies on no other worker. In production that is a broken deploy,
        # not a note.
        log.warning(
            "SECRET_KEY is unset — using a per-process key. Sessions, rider "
            "links and order-history links will not survive a restart or reach "
            "a second worker. Set SECRET_KEY outside local development."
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

    # Paid marketing campaigns, drained to WhatsApp as approved templates.
    #
    # ⚠️ A SEPARATE LOOP FROM `Notifier`, AND NOT A NEAR MISS. That one REFUSES
    # to send outside Meta's 24-hour service window, which is exactly what a
    # marketing template exists to escape — bending it to carry campaigns would
    # have meant making its window check conditional, and that check is what
    # stands between this product and a policy violation. See
    # `app/marketing/sender.py`.
    campaign_sender = CampaignSender(SessionLocal)
    app.state.campaign_sender = campaign_sender
    try:
        await campaign_sender.start()
    except Exception:  # noqa: BLE001
        log.exception(
            "campaign sender failed to start; paid campaigns will wait in Postgres"
        )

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
    rider_inviter = RiderInviter(SessionLocal)
    rider_notifier = RiderNotifier(SessionLocal)
    app.state.rider_notifier = rider_notifier
    try:
        await rider_notifier.start()
    except Exception:  # noqa: BLE001
        log.exception("rider notifier failed to start; no rider will get a link")

    # The tenth loop of the shape, and the quietest: it sends a rider the
    # Android app once and then has nothing to do until somebody hires again.
    # Sends nothing at all while `RIDER_APP_TEMPLATE` is unset — riders keep
    # the web page, which is what every rider had before the app existed.
    app.state.rider_inviter = rider_inviter
    try:
        await rider_inviter.start()
    except Exception:  # noqa: BLE001
        log.exception("rider inviter failed to start; no rider will get the app")

    # ⚠️ THE ONLY LAYER THAT REACHES A POCKETED PHONE. The console's chime needs
    # its tab open and the screen on; this reaches a locked handset. It is a
    # backstop, not a receipt — only an order still unaccepted after
    # `owner_alert_after_seconds` is worth interrupting somebody for, and a
    # kitchen watching the board is never messaged at all.
    owner_alerter = OwnerAlerter(SessionLocal)
    app.state.owner_alerter = owner_alerter
    try:
        await owner_alerter.start()
    except Exception:  # noqa: BLE001
        log.exception("owner alerter failed to start; no owner will be chased")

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

    # Restaurant-owned Pidge wallets -> support email. This is separate from
    # NOKVO's prepaid delivery wallet: it mirrors provider funds when Pidge
    # exposes them, and otherwise warns from a funds-refused booking.
    pidge_wallet_monitor = PidgeWalletMonitor(SessionLocal)
    app.state.pidge_wallet_monitor = pidge_wallet_monitor
    try:
        await pidge_wallet_monitor.start()
    except Exception:  # noqa: BLE001
        log.exception("pidge wallet monitor failed to start; provider wallets may drift")

    # Subscriptions. ⚠️ THE TENTH LOOP, AND THE ONLY ONE WHOSE ABSENCE COSTS
    # MONEY RATHER THAN LATENCY: PayU does not debit on its own, so a
    # deployment running without this collects the consent transaction and then
    # nothing for the rest of every term. Started unconditionally, like the
    # others — a deployment with no PayU credentials finds no work and costs
    # nothing, while a conditional start would leave one that gained
    # credentials later billing nobody until somebody restarted it.
    billing_reconciler = BillingReconciler(SessionLocal)
    app.state.billing_reconciler = billing_reconciler
    try:
        await billing_reconciler.start()
    except Exception:  # noqa: BLE001
        log.exception("billing reconciler failed to start; NO SUBSCRIPTION WILL "
                      "BE COLLECTED until this process is restarted")

    # ⚠️ IT QUEUES AND CONFIRMS, AND SENDS NOTHING. The decision on payouts was
    # that everything is automated except the moment money leaves — so this loop
    # computes batches and asks about released ones, and a person releases. A
    # deployment with no Payouts credentials still builds the queue, which is
    # the report that must never go dark.
    payout_builder = PayoutBuilder(SessionLocal)
    app.state.payout_builder = payout_builder
    try:
        await payout_builder.start()
    except Exception:  # noqa: BLE001
        log.exception("payout builder failed to start; NOTHING WILL BE QUEUED "
                      "FOR SETTLEMENT until this process is restarted")

    # ⚠️ IT ENDS TERMS ALWAYS, AND DESTROYS NOTHING UNLESS TOLD TO. The
    # term-end pass shuts the kitchen of a restaurant whose owner cancelled —
    # reversible, and the thing they asked for. The purge pass is gated behind
    # `cancellation_purge_enabled`, which defaults False, because it is the only
    # unattended hard delete in this system. README §182.
    cancellation_sweeper = CancellationSweeper(SessionLocal)
    app.state.cancellation_sweeper = cancellation_sweeper
    try:
        await cancellation_sweeper.start()
    except Exception:  # noqa: BLE001
        log.exception("cancellation sweeper failed to start; A CANCELLED "
                      "RESTAURANT WILL KEEP TRADING past its term end until "
                      "this process is restarted")

    # ⚠️ A SAFETY NET UNDER THE STAFF BUTTON, AND THE DINER PAYS IF IT IS
    # ABSENT. A table sitting nobody closed keeps resolving every phone that
    # scanned it to the table's shared cart, so those diners cannot order
    # delivery or collection at all — §190 named this before dine-in shipped
    # and §200 found an open sitting in production the day it did.
    sitting_sweeper = SittingSweeper(SessionLocal)
    app.state.sitting_sweeper = sitting_sweeper
    try:
        await sitting_sweeper.start()
    except Exception:  # noqa: BLE001
        log.exception("sitting sweeper failed to start; A TABLE NOBODY CLOSES "
                      "WILL KEEP ITS DINERS ON THE DINE-IN PATH, unable to "
                      "order delivery, until this process is restarted")

    try:
        yield
    finally:
        await inbox.stop()
        # Cancels unpaid rounds, so it stops before the loops that move money.
        # A tick interrupted mid-teardown runs again next start: `close()` is
        # idempotent and `closed_at` makes a second pass a no-op.
        await sitting_sweeper.stop()
        # Writes no orders either, and a tick interrupted mid-teardown simply
        # runs again next start — `ended_at` makes both passes idempotent.
        await cancellation_sweeper.stop()
        # Moves no money and writes no orders, so it stops first.
        await payout_builder.stop()
        # Writes no orders, so it stops early — reverse start order.
        await billing_reconciler.stop()
        await pidge_wallet_monitor.stop()
        await wallet_warner.stop()
        await rider_notifier.stop()
        await rider_inviter.stop()
        await owner_alerter.stop()
        # Reverse start order, and the two loops that WRITE ORDERS first: the
        # dispatcher (a pickup advances an order) and the sweeper. Stopping
        # them before the notifier means no message is queued with nothing left
        # running to send it.
        await dispatcher.stop()
        await catalog_syncer.stop()
        await reconciler.stop()
        await sweeper.stop()
        await campaign_sender.stop()
        await notifier.stop()
        await projector.stop()
        await relay.stop()


app = FastAPI(title="NOKVO Dine", version="0.1.0", lifespan=lifespan)

# ⚠️ ADDED FIRST, WHICH MEANS IT RUNS OUTERMOST. Starlette applies middleware
# in reverse, so this wraps CORS and every route — a request rejected by CORS is
# still a request, and an exception raised inside one still needs a request id
# on its log lines.
app.add_middleware(RequestContextMiddleware)

app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_origins,
    allow_credentials=True,  # required for the session cookie
    allow_methods=["*"],
    allow_headers=["*"],
)

app.include_router(auth.router)
app.include_router(admin.router)
app.include_router(documents.router)
app.include_router(ultra.router)
app.include_router(billing.router)
app.include_router(billing.hooks)
# The diner's payment page. Public and unauthenticated by design — see
# `app/api/pay.py` on why the `dk…` id alone is the whole URL.
app.include_router(pay.router)
app.include_router(menu.router)
app.include_router(orders.router)
app.include_router(analytics.router)
app.include_router(marketing.router)
app.include_router(diner.router)
app.include_router(discovery.router)
app.include_router(whatsapp.router)
app.include_router(webhooks.router)
# The data-exchange endpoint for the order tracker — the one Flow that is live
# rather than baked at send time. Authenticated by a path token and by being
# unable to decrypt anything else.
app.include_router(flows.router)
app.include_router(delivery.router)
app.include_router(courier.router)
app.include_router(pricing.router)
# `/api/photos` — the pictures `/dine` shows. Owner-facing and tenant-scoped.
app.include_router(photos.router)
# README §206. When the kitchen takes orders — its own router for
# `pricing.py`'s reason: opening hours are not a delivery setting.
app.include_router(hours.router)
# The tables a diner can sit at and the QR codes printed on them (§189).
# Its own router rather than a corner of the menu: a table is not a dish,
# and the only thing the two share is the console they are managed from.
app.include_router(tables.router)
app.include_router(settlement.router)
# The owner's own plan, and the button that ends it. README §182. Tenant
# scoped: it takes no `restaurant_id`, and `test_route_authz` enforces that.
app.include_router(subscription.router)
app.include_router(places.router)
# Two mounts, one module. `partners.public_router` is `POST /api/join`, the
# form on the `/partners` marketing page, and is open to the internet;
# `partners.router` is the staff list at `/api/admin/leads`, behind
# `require_superadmin`. Named separately here so the public half is visible at
# the mount point rather than buried — see `app/api/partners.py`.
app.include_router(partners.public_router)
app.include_router(partners.router)
# Public and unauthenticated: a rider holds a link, not a session. Registered
# beside the courier webhook because both are reached by a token in the path.
app.include_router(rider_app.router)
app.include_router(self_delivery.router)
# The restaurant's own wallet, tenant-scoped; and Razorpay's webhook, which is
# authenticated by a path token and a body signature rather than a session.
# The diner's own order history and its documents. Public and
# unauthenticated, authenticated by a signed token in the path — the
# widest such token in the system; see `app/api/history.py`.
app.include_router(history.router)
app.include_router(support.router)
app.include_router(feedback.router)
app.include_router(feedback.ultra_router)
app.include_router(terms.router)
# The published policies — customer terms, both privacy policies, both deletion
# policies. Public, beside `terms.router` because they are the same kind of
# thing: a document a stranger has to be able to read. The agreement stays in
# `terms.py`, which also records who accepted it.
app.include_router(legal.router)
app.include_router(wallet.router)
app.include_router(wallet.hooks)
app.include_router(router_api)
app.include_router(chat_api)


@app.get("/health")
async def health() -> dict[str, str]:
    """Liveness. Cheap, no I/O, "this process is running".

    ⚠️ THIS USED TO BE THE ONLY HEALTH CHECK, AND IT LIED. It answered 200 with
    Postgres unreachable, with every background loop dead and with every order
    failing — so an uptime monitor pointed at it reported green straight through
    an outage. It is still exactly this cheap on purpose, because a liveness
    probe that can block is a liveness probe that restarts a healthy container
    under load. `/ready` is the one that can say no.
    """
    return {"status": "ok"}


@app.get("/ready")
async def ready(response: Response) -> dict[str, object]:
    """Readiness. The endpoint that is allowed to say no.

    ⚠️ THIS IS WHAT UPTIME MONITORING WATCHES, not `/health`. Three checks, and
    each one is a real outage this system can have without noticing:

      database   — everything fails, and nothing else here would tell you
      loops      — nine of them run inside this process and die silently;
                   `app/core/observability.py` argues why that is the worst
                   failure mode the architecture has
      secret_key — an ephemeral key means every link the product hands out
                   dies at restart. A deployment fault, not a warning.

    503 with a per-check body rather than a bare status, because "not ready" is
    not actionable and "database: timed out" is.
    """
    checks: dict[str, object] = {}

    # A short timeout on purpose: a readiness probe that waits 30 seconds for a
    # dead database has already failed, it just has not said so yet.
    try:
        async with asyncio.timeout(2.0):
            async with SessionLocal() as db:
                await db.execute(text("SELECT 1"))
        checks["database"] = "ok"
    except Exception as exc:  # noqa: BLE001 — any failure is a failure
        checks["database"] = f"unavailable: {type(exc).__name__}"

    stale = observability.stale_loops()
    checks["loops"] = (
        "ok" if not stale else {"stale_seconds": stale}
    )

    checks["secret_key"] = (
        "ephemeral" if settings.secret_key_is_ephemeral else "ok"
    )

    ok = all(value == "ok" for value in checks.values())
    if not ok:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE
    return {"status": "ok" if ok else "degraded", "checks": checks}


@app.get("/metrics")
async def metrics() -> Response:
    """Prometheus scrape target.

    ⚠️ NOT PUBLISHED. It names model deployments, tenant ids and order volumes,
    so the Caddyfile does not route it and Prometheus reaches it over the
    droplet's loopback. Mounted on the app rather than a second port because a
    second port is a second thing to firewall correctly.
    """
    if not settings.metrics_enabled:
        return Response(status_code=status.HTTP_404_NOT_FOUND)
    return Response(
        content=observability.render(), media_type=CONTENT_TYPE_LATEST
    )
