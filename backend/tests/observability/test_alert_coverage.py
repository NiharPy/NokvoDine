"""Every alert rule must reference a metric that something actually writes.

⚠️ THIS SUITE EXISTS BECAUSE THREE OF SEVEN ALERT RULES COULD NEVER FIRE.
`nokvo_whatsapp_sends_total`, `nokvo_invoice_issue_failures_total` and
`nokvo_outbox_pending` were all declared in `app/core/observability.py`, all
alerted on in `deploy/prometheus/alerts.yml`, and all incremented by nothing at
all. `nokvo_orders_total` and `nokvo_notifications_pending` were dead too, with
no rule to notice.

⚠️ AND NONE OF IT WOULD HAVE FAILED A TEST, WHICH IS THE ACTUAL LESSON. The
metric was defined, so `/metrics` rendered it; the rule was valid, so Prometheus
loaded it. A counter that nothing increments produces no series, and
`sum(rate(...))` over no series is empty — so `WhatsAppSendsFailing` was not a
broken alert, it was a silent one, in a file whose entire subject is that
silence is this system's dangerous failure mode.

Two things are pinned here:

  * every `nokvo_*` name in an alert expression is a metric this code declares —
    which catches a rule that outlives a rename;
  * every metric an alert depends on has a test below proving something writes
    it — which is the half that was missing.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest
import yaml

from app.core import observability as obs

from tests.cart.conftest import DINER

pytestmark = pytest.mark.asyncio

ALERTS = Path(__file__).resolve().parents[3] / "deploy/prometheus/alerts.yml"

#: `_total` is the suffix `prometheus_client` appends to a Counter when it
#: renders, and it is how the alert file spells them. The registry knows them
#: without it.
_SUFFIXES = ("_total", "_count", "_sum", "_bucket")


def _declared() -> set[str]:
    return {metric.name for metric in obs.REGISTRY.collect()}


def _referenced() -> set[str]:
    rules = yaml.safe_load(ALERTS.read_text())["groups"][0]["rules"]
    names: set[str] = set()
    for rule in rules:
        names.update(re.findall(r"\bnokvo_[a-z_]+\b", rule["expr"]))
    return names


def _base(name: str) -> str:
    for suffix in _SUFFIXES:
        if name.endswith(suffix):
            return name[: -len(suffix)]
    return name


def test_every_alert_references_a_metric_that_exists():
    """A rule naming a metric nothing declares is a rule that cannot fire."""
    referenced = _referenced()
    # ⚠️ OR THIS WHOLE FILE PASSES ON A PARSE THAT FOUND NOTHING. A moved
    # alerts.yml, or a regex that stops matching, would otherwise turn both
    # static tests green while checking exactly zero rules.
    assert len(referenced) >= 10, (
        f"only {len(referenced)} metric references parsed out of {ALERTS} — "
        "the file moved or the expressions changed shape."
    )
    missing = sorted(
        name for name in referenced if _base(name) not in _declared()
    )
    assert not missing, (
        "these alert rules reference metrics that do not exist: "
        f"{missing}. A rule on a missing series never fires — it does not "
        "error, it is simply always false."
    )


def test_the_alerted_metrics_are_the_ones_covered_below():
    """The guard on this file: a new alert needs a test that its metric moves.

    ⚠️ THIS IS THE TEST THAT WOULD HAVE CAUGHT THE ORIGINAL BUG, and it is
    deliberately a maintenance burden. Adding a rule to `alerts.yml` fails here
    until somebody proves, below, that the metric it watches is written by
    something. That is the whole difference between an alert and a decoration.
    """
    covered = {
        "nokvo_loop_heartbeat_seconds",
        "nokvo_loop_interval_seconds",
        "nokvo_loop_errors_total",
        "nokvo_whatsapp_sends_total",
        "nokvo_outbox_pending",
        "nokvo_notifications_pending",
        "nokvo_inbound_pending",
        "nokvo_invoice_issue_failures_total",
        "nokvo_llm_fallbacks_total",
        "nokvo_flows_missing",
        "nokvo_http_requests_total",
        "nokvo_address_verification_retries_total",
        "nokvo_messages_gated_total",
    }
    uncovered = sorted(_referenced() - covered)
    assert not uncovered, (
        f"{uncovered} is alerted on but has no test proving anything writes "
        "it. Add one to this package before relying on the rule."
    )


def _value(name: str, **labels) -> float:
    return obs.REGISTRY.get_sample_value(name, labels or None) or 0.0


# ----------------------------------------------------------------- whatsapp


async def test_a_successful_send_is_counted():
    """`WhatsAppSendsFailing` compares errors against this."""
    from app.channels.base import record_send

    before = _value(
        "nokvo_whatsapp_sends_total",
        provider="meta_cloud",
        outcome="ok",
        error_code="none",
    )
    with record_send("meta_cloud"):
        pass
    after = _value(
        "nokvo_whatsapp_sends_total",
        provider="meta_cloud",
        outcome="ok",
        error_code="none",
    )
    assert after == before + 1


async def test_a_refused_send_is_counted_under_its_meta_error_code():
    """⚠️ 131037 AND 131030 MUST BE DISTINGUISHABLE.

    Both look like silence from outside and they are entirely different
    problems: a number with no approved display name, and a recipient who is
    not on the allow-list. Months of sign-in codes were lost to the first. The
    label is what lets a dashboard tell them apart.
    """
    from app.channels.base import SendError, record_send

    before = _value(
        "nokvo_whatsapp_sends_total",
        provider="meta_cloud",
        outcome="error",
        error_code="131037",
    )
    ok_before = _value(
        "nokvo_whatsapp_sends_total",
        provider="meta_cloud",
        outcome="ok",
        error_code="none",
    )
    with pytest.raises(SendError):
        with record_send("meta_cloud"):
            raise SendError(
                'meta send failed HTTP 400: {"error":{"code":131037}}',
                permanent=True,
            )
    after = _value(
        "nokvo_whatsapp_sends_total",
        provider="meta_cloud",
        outcome="error",
        error_code="131037",
    )
    assert after == before + 1

    # ⚠️ AND THE SUCCESS COUNTER DID NOT MOVE. `record_send` re-raises, so the
    # `else` path must not run — a refused send counted as both an error and a
    # success would make the ratio `WhatsAppSendsFailing` reads meaningless.
    assert (
        _value(
            "nokvo_whatsapp_sends_total",
            provider="meta_cloud",
            outcome="ok",
            error_code="none",
        )
        == ok_before
    )


async def test_a_transport_failure_has_no_code_rather_than_a_wrong_one():
    """No code in the message must not become a made-up label."""
    from app.channels.base import SendError, record_send

    before = _value(
        "nokvo_whatsapp_sends_total",
        provider="meta_cloud",
        outcome="error",
        error_code="none",
    )
    with pytest.raises(SendError):
        with record_send("meta_cloud"):
            raise SendError("meta cloud api unreachable: timed out")
    assert (
        _value(
            "nokvo_whatsapp_sends_total",
            provider="meta_cloud",
            outcome="error",
            error_code="none",
        )
        == before + 1
    )


async def test_a_tenant_with_no_connection_is_counted_too():
    """⚠️ `NullChannel` IS A FAILURE WITH NO OTHER SYMPTOM.

    It raises a non-permanent `SendError`, so the notifier keeps the row and
    retries forever — correct, and completely quiet. `provider="null"` on the
    dashboard is a connection that was never made.
    """
    from app.channels.base import NullChannel, SendError

    before = _value(
        "nokvo_whatsapp_sends_total",
        provider="null",
        outcome="error",
        error_code="none",
    )
    with pytest.raises(SendError):
        await NullChannel("no live connection").send({"to": "919876500011"})
    assert (
        _value(
            "nokvo_whatsapp_sends_total",
            provider="null",
            outcome="error",
            error_code="none",
        )
        == before + 1
    )


async def test_the_development_allow_list_guard_is_not_a_send(monkeypatch):
    """A message held back in development must not count as delivered.

    `blocked_recipient` returns before the HTTP call, so `record_send` never
    wraps it — this pins that, because a dev process inflating the success
    counter would make the error ratio meaningless.
    """
    from app.channels.meta import MetaChannel
    from app.core.config import settings

    monkeypatch.setattr(type(settings), "is_production", property(lambda _: False))
    monkeypatch.setattr(settings, "dev_allowed_recipients", [], raising=False)

    channel = MetaChannel("token", "phone-id")
    before = _value(
        "nokvo_whatsapp_sends_total",
        provider="meta_cloud",
        outcome="ok",
        error_code="none",
    )
    assert await channel.send({"to": "919999900000", "text": {"body": "hi"}}) == ""
    assert (
        _value(
            "nokvo_whatsapp_sends_total",
            provider="meta_cloud",
            outcome="ok",
            error_code="none",
        )
        == before
    )


def test_error_code_is_shared_with_the_sign_in_chain():
    """One parser, two callers — see the note in `app/identity/sender.py`."""
    from app.channels.base import error_code as at_the_channel
    from app.identity.sender import error_code as in_the_sign_in_chain

    assert at_the_channel is in_the_sign_in_chain
    assert at_the_channel(Exception('... {"code":131030} ...')) == 131030
    assert at_the_channel(Exception("no code here")) is None


# ------------------------------------------------------------------ orders


async def test_an_invoice_failure_is_counted_and_the_order_still_completes(
    db, restaurant, menu, monkeypatch
):
    """⚠️ THE TWO HALVES OF §65, AND THEY MUST BOTH HOLD.

    Completing the order anyway is correct — the food was delivered, and
    refusing to record a fact about the world because a document could not be
    numbered is the tail wagging the dog. That correctness is exactly why the
    failure has no other symptom: nothing errors, the diner is served, and a
    tax document simply does not exist until somebody looks months later.

    `InvoiceIssueFailing` is the only thing that would say so, and it was
    watching a counter nothing incremented.
    """
    from app.cart.service import CartService
    from app.invoicing import service as invoicing
    from app.models.order import OrderStatus
    from app.orders.service import OrderService

    carts = CartService(db)
    await carts.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    orders = OrderService(db)
    order = await orders.place_order(restaurant.id, DINER)

    async def _explode(*_args, **_kwargs):
        raise RuntimeError("the numbering series is exhausted")

    monkeypatch.setattr(invoicing, "issue", _explode)

    before = _value("nokvo_invoice_issue_failures_total")
    for status in (OrderStatus.preparing, OrderStatus.ready, OrderStatus.completed):
        order = await orders.set_status(restaurant.id, order.code, status)

    assert order.status is OrderStatus.completed, (
        "a document that could not be numbered must never un-complete an order"
    )
    assert _value("nokvo_invoice_issue_failures_total") == before + 1


async def test_a_status_transition_is_counted_once_it_has_committed(
    db, restaurant, menu
):
    """⚠️ AFTER THE COMMIT, so the counter cannot outrun the database.

    Incrementing beside `order.status = status` would count transitions a later
    failure in the same unit of work rolled back — a metric claiming more
    orders were accepted than exist.
    """
    from app.cart.service import CartService
    from app.models.order import OrderStatus
    from app.orders.service import OrderService

    carts = CartService(db)
    await carts.add_item(restaurant.id, DINER, menu["chicken_biryani"].id, 1)
    orders = OrderService(db)
    order = await orders.place_order(restaurant.id, DINER)

    before = _value("nokvo_orders_total", status="preparing")
    await orders.set_status(restaurant.id, order.code, OrderStatus.preparing)
    assert _value("nokvo_orders_total", status="preparing") == before + 1

    # ⚠️ AND AN IDEMPOTENT RE-TAP IS NOT A TRANSITION. `set_status` returns
    # early when the status has not moved — the console can double-tap safely,
    # and the counter must not read that as two orders being accepted.
    await orders.set_status(restaurant.id, order.code, OrderStatus.preparing)
    assert _value("nokvo_orders_total", status="preparing") == before + 1
