"""Metrics, loop heartbeats, and Sentry.

⚠️ THE HEARTBEAT IS THE POINT OF THIS MODULE. Nine background loops run inside
the API process — the outbox relay, the taste projector, the notifier, the SLA
sweeper, the onboarding reconciler, the catalog syncer, the delivery dispatcher,
the rider notifier and the wallet warner. Every one is started in
`app/main.py` inside a `try/except` that logs and continues, and every one runs
`while not self._stopping.is_set()` forever after.

If the notifier's task dies, orders are still accepted, kitchens still see them,
and **no diner is ever told anything again** — while the process stays up, the
port stays open, and every signal the system had before today says it is fine.
That is the failure this exists to make visible: not a crash, a silence.

So each loop stamps `beat()` once per tick, `/ready` compares the stamp against
the loop's own interval, and Prometheus can alert on it. A loop that has not
beaten in three intervals is not idle — it is gone.

⚠️ EVERY METRIC HERE IS CHEAP AND NONE OF THEM TOUCHES THE DATABASE. `/metrics`
is scraped every fifteen seconds forever; a gauge that runs a `COUNT(*)` would
turn monitoring into load. Queue depths are set by the loops that already read
those tables, not sampled by the scrape.
"""

from __future__ import annotations

import logging
import time
from typing import Any

from prometheus_client import (
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

from app.core.config import settings

log = logging.getLogger("nokvo.observability")

#: Our own registry rather than the global default. The default accumulates
#: across imports, which makes a test suite that builds the app twice fail on
#: duplicate series — and it would also collect the process/GC collectors, which
#: say nothing about whether this system is working.
REGISTRY = CollectorRegistry()


def _counter(name: str, doc: str, labels: tuple[str, ...] = ()) -> Counter:
    return Counter(name, doc, labels, registry=REGISTRY)


def _gauge(name: str, doc: str, labels: tuple[str, ...] = ()) -> Gauge:
    return Gauge(name, doc, labels, registry=REGISTRY)


# ------------------------------------------------------------------- loops

#: Unix seconds of each loop's last completed tick. ⚠️ A GAUGE OF A TIMESTAMP,
#: not a counter of ticks, because the question is "how long since" and a
#: counter cannot answer that without remembering the previous scrape.
LOOP_HEARTBEAT = _gauge(
    "nokvo_loop_heartbeat_seconds",
    "Unix time of the last completed tick of a background loop.",
    ("loop",),
)

#: The interval each loop expects to tick at, published so an alert rule can be
#: written once — `time() - heartbeat > 3 * interval` — instead of hardcoding
#: nine different thresholds that drift from the code.
LOOP_INTERVAL = _gauge(
    "nokvo_loop_interval_seconds",
    "The interval a background loop expects to tick at.",
    ("loop",),
)

LOOP_ERRORS = _counter(
    "nokvo_loop_errors_total",
    "Exceptions caught inside a background loop's tick.",
    ("loop",),
)

#: Loop name -> (last beat, expected interval). The in-process mirror of the
#: gauges above, because `/ready` has to read them and a Prometheus gauge is
#: write-only from the application's side.
_BEATS: dict[str, tuple[float, float]] = {}


def register_loop(loop: str, interval_seconds: float) -> None:
    """Declare a loop before it starts, so a loop that NEVER ticks is visible.

    ⚠️ WITHOUT THIS, A LOOP THAT FAILED AT STARTUP HAS NO SERIES AT ALL — and
    an alert on "heartbeat older than N" never fires for a metric that does not
    exist. Registering at start time means the absent tick is a stale timestamp
    rather than a missing one.
    """
    LOOP_INTERVAL.labels(loop=loop).set(interval_seconds)
    LOOP_HEARTBEAT.labels(loop=loop).set(time.time())
    _BEATS[loop] = (time.time(), interval_seconds)


def beat(loop: str) -> None:
    """Record that this loop just completed a tick."""
    now = time.time()
    LOOP_HEARTBEAT.labels(loop=loop).set(now)
    interval = _BEATS.get(loop, (now, 60.0))[1]
    _BEATS[loop] = (now, interval)


def loop_error(loop: str) -> None:
    LOOP_ERRORS.labels(loop=loop).inc()


def stale_loops(now: float | None = None) -> dict[str, float]:
    """Loops whose last tick is older than three of their own intervals.

    Three rather than one: a loop doing real work on a slow database can miss a
    beat, and a readiness check that flaps on ordinary latency gets muted, which
    costs more than it catches.
    """
    moment = now if now is not None else time.time()
    return {
        loop: round(moment - last, 1)
        for loop, (last, interval) in _BEATS.items()
        if moment - last > interval * 3
    }


def forget_loops() -> None:
    """Test seam. Nothing in the application calls this."""
    _BEATS.clear()


# ------------------------------------------------------------- sampling

#: Last time each throttled measurement was taken.
_SAMPLED: dict[str, float] = {}


def due(key: str, every: float = 15.0) -> bool:
    """True at most once per `every` seconds for `key`.

    ⚠️ THIS IS WHAT LETS A QUEUE-DEPTH GAUGE BE A `COUNT(*)` WITHOUT BECOMING
    LOAD. The module rule above still holds — the SCRAPE touches no database —
    but a queue depth has to come from somewhere, and the honest place is the
    loop that already has a session open and an index on exactly that
    predicate. The danger is the tick RATE: the relay ticks every 2 seconds
    under load, and a count per tick would mean the busiest moment on the
    platform is also when monitoring adds the most queries.

    15 seconds by default because that is the scrape interval. A gauge updated
    more often than it is read is work nobody can observe.
    """
    now = time.time()
    if now - _SAMPLED.get(key, 0.0) < every:
        return False
    _SAMPLED[key] = now
    return True


def forget_samples() -> None:
    """Test seam, so a test does not inherit another test's throttle."""
    _SAMPLED.clear()


# -------------------------------------------------------------------- http

REQUESTS = _counter(
    "nokvo_http_requests_total",
    "HTTP requests handled.",
    ("method", "route", "status"),
)

REQUEST_SECONDS = Histogram(
    "nokvo_http_request_duration_seconds",
    "How long a request took.",
    ("method", "route"),
    registry=REGISTRY,
)

# ---------------------------------------------------------------- whatsapp

#: ⚠️ 131037 AND 131030 ARE BOTH ALREADY KNOWN FAILURE MODES HERE and both are
#: invisible today — `app/identity/sender.py` records months of sign-in codes
#: silently refused. The error code is a label so a dashboard can tell "this
#: number is not approved" from "this recipient is not allow-listed", which are
#: entirely different problems with entirely different fixes.
WHATSAPP_SENDS = _counter(
    "nokvo_whatsapp_sends_total",
    "Outbound WhatsApp messages, by outcome.",
    ("provider", "outcome", "error_code"),
)

#: ⚠️ WHY A FLOW WAS NOT SENT. Falling back to the button cart is correct
#: behaviour, but it was silent — so "the bot stopped using flows" had four
#: possible causes and no way to tell them apart. `reason="not_provisioned"` is
#: the only one that is a fault; the rest are ordinary. See README §68.
FLOW_SKIPS = _counter(
    "nokvo_flow_skips_total",
    "Times a WhatsApp Flow was not sent, by reason.",
    ("flow", "reason"),
)

#: ⚠️ DINERS WHO WROTE IN AND WERE DELIBERATELY NOT ANSWERED, AND THE ONLY
#: NUMBER THAT WOULD HAVE CAUGHT EITHER OF THE TWO INCIDENTS THAT MADE IT.
#:
#: Both gates in `app/api/webhooks.py:handle_inbound` are CORRECT — a switched
#: off bot must stay quiet, and a conversation the owner is running by hand
#: must not be talked over. That correctness is exactly the problem: the path
#: logs nothing an operator sees, composes no reply, raises nothing, and marks
#: the message `ignored` in a table nobody reads. It is indistinguishable, from
#: outside and from inside, from a business ignoring its customers.
#:
#: §150: 54 messages dropped over three days, found only because a person
#: asked. §152: 73 in twenty-four hours, same cause, four days later.
#:
#: `reason` separates them because the fixes are different: `bot_disabled` is
#: restaurant-wide and somebody must flip a switch back; `conversation_paused`
#: is one diner and self-expires after `app/messaging/gate.py:PAUSE`.
MESSAGES_GATED = _counter(
    "nokvo_messages_gated_total",
    "Inbound diner messages deliberately not answered, by which gate closed.",
    ("reason",),
)

#: ⚠️ ORDERS FORGOTTEN BECAUSE THE DINER WENT SILENT — the only measurement of
#: how much the 15-minute window actually costs. `had_cart="true"` is a diner
#: who lost assembled food; `"false"` is one who lost only a half-answered
#: prompt. If the first climbs, the window is too short and
#: `ORDERING_IDLE_RESET_MINUTES` is the dial — which is why that is a setting
#: and not a constant. See `app/chat/idle.py`.
IDLE_RESETS = _counter(
    "nokvo_idle_resets_total",
    "In-progress orders forgotten after diner silence.",
    ("had_cart",),
)

#: Live tenants missing a flow id, set by the reconciler's repair pass. A
#: non-zero value that does not fall is a WABA that cannot hold flows at all.
FLOWS_MISSING = _gauge(
    "nokvo_flows_missing",
    "Live WhatsApp accounts with a flow id still null.",
    ("flow",),
)

#: ⚠️ WHY THE HOURLY REPAIR DECLINED TO RUN AT ALL, which is a different
#: question from `FLOW_SKIPS` and was the one nothing could answer. §68 named
#: every reason a flow is not SENT, but `repair_flows` still had a bare
#: `return []` for a missing token or WABA id — so a tenant whose repair could
#: never start looked exactly like one whose repair kept failing, and neither
#: `FLOWS_MISSING` falling nor a log line distinguished them.
#:
#: A sustained non-zero value here means the row itself is wrong, not Meta:
#: no repair request was ever put on the wire.
#: ⚠️ META'S OWN ALERTS ABOUT OUR FLOWS, which the app was not subscribed to
#: until 2026-09-09. `ENDPOINT_ERROR_RATE` and `CLIENT_ERROR_RATE` are how a
#: broken encryption key announces itself; a tracker that cannot be decrypted
#: shows up here and nowhere else we own.
FLOW_ALERTS = _counter(
    "nokvo_flow_alerts_total",
    "Flow alerts received from Meta, by event.",
    ("event",),
)

FLOW_REPAIR_BLOCKED = _counter(
    "nokvo_flow_repair_blocked_total",
    "Times the flow repair pass could not start, by reason.",
    ("reason",),
)

#: ⚠️ A GOOGLE-VERIFIED PICK IS NOW REQUIRED TO PLACE AN ORDER — there is no
#: verbatim fallback left (see `app/chat/address.py`, `app/chat/navigation.py`
#: `AddressNavigation.from_text`/`._picked`). `reason="unconfigured"` sustained
#: in production means every diner is being sent back to retype forever, which
#: looks identical to "people keep mistyping" unless this is watched — that is
#: what this counter is for. `reason="no_match"` covers both "Google found
#: nothing" and "Google errored", which `Places.suggest` deliberately does not
#: distinguish (see its docstring).
ADDRESS_VERIFICATION_RETRIES = _counter(
    "nokvo_address_verification_retries_total",
    "Times a diner was sent back to retype because no Google-verified "
    "address could be confirmed.",
    ("reason",),
)

# ------------------------------------------------------------------ orders

ORDERS = _counter(
    "nokvo_orders_total", "Order status transitions.", ("status",)
)

INVOICE_FAILURES = _counter(
    "nokvo_invoice_issue_failures_total",
    "Orders that completed without their tax invoice being issued.",
)

#: Set by the loops that already read these tables — never sampled by the
#: scrape. See the module docstring.
OUTBOX_PENDING = _gauge("nokvo_outbox_pending", "Undrained outbox events.")
NOTIFICATIONS_PENDING = _gauge(
    "nokvo_notifications_pending", "Unsent diner notifications."
)

#: ⚠️ THE INBOUND HALF, AND THE ONE WITH NO OTHER SYMPTOM. An undrained outbox
#: eventually shows up as a diner not being told something; an undrained INBOX
#: is a diner who wrote in and got nothing back, while the webhook still
#: answers 200 to Meta and the rows pile up in `inbound_messages`. Set by
#: `InboxWorker.drain_once`, which already reads that table.
INBOUND_PENDING = _gauge(
    "nokvo_inbound_pending", "Inbound messages waiting to be processed."
)

# --------------------------------------------------------------------- llm

LLM_TOKENS = _counter(
    "nokvo_llm_tokens_total", "Tokens billed.", ("model", "kind")
)

LLM_SECONDS = Histogram(
    "nokvo_llm_latency_seconds",
    "Time to a complete model response.",
    ("model",),
    registry=REGISTRY,
)

LLM_FALLBACKS = _counter(
    "nokvo_llm_fallbacks_total",
    "Times a 429 pushed a turn onto a higher tier.",
    ("from_model", "to_model"),
)

LLM_CALLS = _counter(
    "nokvo_llm_calls_total", "Model calls, by outcome.", ("model", "status")
)


def render() -> bytes:
    return generate_latest(REGISTRY)


# ------------------------------------------------------------------ sentry


def _before_send(event: dict, _hint: dict) -> dict | None:
    """Scrub every event through the same rules the logs use.

    ⚠️ ONE DEFINITION, TWO CONSUMERS. If Sentry had its own idea of what is
    sensitive, the two would drift and the looser one would decide. So this
    calls `redact` — the same function the log processor calls — over the
    message, the exception values and the extra context.
    """
    from app.core.redaction import redact

    for field in ("message", "extra", "tags", "request", "contexts", "user"):
        if field in event:
            event[field] = redact(event[field], field)

    exception = event.get("exception", {})
    for entry in exception.get("values", []) if isinstance(exception, dict) else []:
        if "value" in entry:
            entry["value"] = redact(entry["value"])
    return event


def init_sentry() -> bool:
    """Start Sentry if a DSN is configured. Returns whether it did."""
    if not settings.sentry_dsn:
        return False

    import sentry_sdk
    from sentry_sdk.integrations.asyncio import AsyncioIntegration
    from sentry_sdk.integrations.fastapi import FastApiIntegration
    from sentry_sdk.integrations.logging import LoggingIntegration
    from sentry_sdk.integrations.starlette import StarletteIntegration

    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.sentry_environment,
        # ⚠️ NEVER TRUE. `send_default_pii` attaches request bodies, headers and
        # cookies — which on this application means a diner's address, their
        # phone number and a session cookie, sent to a third party.
        send_default_pii=False,
        traces_sample_rate=settings.sentry_traces_sample_rate,
        before_send=_before_send,
        integrations=[
            StarletteIntegration(),
            FastApiIntegration(),
            AsyncioIntegration(),
            # ⚠️ `event_level=None` IS WHAT KEEPS THE FREE TIER ALIVE.
            # The default ships every `log.error(...)` as an event, and this
            # codebase logs errors deliberately and often — every failed
            # WhatsApp send, every loop tick that caught something. Nine loops
            # ticking every five seconds and failing would spend 5,000 events in
            # under two hours, exactly when the quota is needed. Unhandled
            # exceptions still arrive; deliberate error logs go to Loki, where
            # they belong and cost nothing.
            LoggingIntegration(level=logging.INFO, event_level=None),
        ],
    )
    return True


def capture_loop_error(loop: str, exc: BaseException) -> None:
    """Report a loop failure to Sentry, at most once per loop per hour.

    ⚠️ THE RATE LIMIT IS THE FEATURE. A loop raising on every tick is the
    single most likely way to exhaust a 5,000-event month, and it is also the
    case where the 720th copy of an event says nothing the first did not.
    """
    loop_error(loop)
    if not settings.sentry_dsn:
        return

    now = time.time()
    last = _LAST_REPORTED.get(loop, 0.0)
    if now - last < LOOP_REPORT_INTERVAL:
        return
    _LAST_REPORTED[loop] = now

    import sentry_sdk

    with sentry_sdk.push_scope() as scope:
        scope.set_tag("loop", loop)
        sentry_sdk.capture_exception(exc)


#: One report per loop per hour.
LOOP_REPORT_INTERVAL = 3600.0
_LAST_REPORTED: dict[str, float] = {}


def reset_rate_limit() -> None:
    """Test seam."""
    _LAST_REPORTED.clear()
