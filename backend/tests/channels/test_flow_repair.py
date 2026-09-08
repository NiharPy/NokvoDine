"""Flows that onboarding failed to provision, and how they get fixed.

⚠️ THE BUG THIS PINS. `OnboardingService.activate()` provisions the cart,
customize and tracking flows once, best-effort — each catches its own exception
so that a flow which will not build cannot stop a restaurant going live. That
trade is right and stays.

What was missing is the other half. `POLLED` is
`(link_sent, awaiting_meta)`, so **a live account is never looked at again** —
an id that came back null stayed null forever, with no retry and no repair path.
The visible symptom was "the bot stopped using WhatsApp Flows", weeks after the
Meta call that actually failed, and nothing connected the two.
"""

from __future__ import annotations

import pytest

from app.models.whatsapp import ConnectionStatus

pytestmark = pytest.mark.asyncio


class FakeMeta:
    """Answers `ensure_order_flow` the way Meta does — 200 with a body."""

    def __init__(self, *, fail: bool = False, validation_errors=None) -> None:
        self.fail = fail
        self.validation_errors = validation_errors or []
        self.calls: list[str] = []

    async def ensure_order_flow(
        self, waba_id, token, name, flow_json, endpoint_uri=None
    ):
        # ⚠️ `endpoint_uri` IS ONLY PASSED FOR THE TRACKER, and it is the one
        # flow with a data-exchange endpoint. A fake that did not accept it
        # would fail the tracking case for the wrong reason.
        self.calls.append(name)
        if self.fail:
            raise RuntimeError("Meta said no")
        return {
            "id": f"flow-{len(self.calls)}",
            "validation_errors": self.validation_errors,
        }


@pytest.fixture(autouse=True)
def tracking_endpoint(monkeypatch):
    """⚠️ THE TRACKER NEEDS AN ENDPOINT OR IT IS SKIPPED BY DESIGN.
    `_tracking_endpoint()` returns None unless both `PUBLIC_BASE_URL` and
    `DELIVERY_CALLBACK_TOKEN` are set, because Meta validates
    `data_api_version` against a registered URI and a flow without one opens to
    an error on a diner's phone. A deployment missing either therefore has a
    permanently null `tracking_flow_id` — a real cause, distinct from a failed
    API call, and `test_a_missing_endpoint_skips_only_the_tracker` pins it.
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "public_base_url", "https://example.test")
    monkeypatch.setattr(settings, "delivery_callback_token", "tok")


def _service(db, meta):
    from app.onboarding.service import OnboardingService

    service = OnboardingService(db, provider=None)
    service._meta = lambda: meta  # noqa: SLF001
    return service


# ------------------------------------------------------------------ repair


async def test_a_live_account_missing_every_flow_is_repaired(
    db, restaurant, make_account
):
    account = await make_account(restaurant, status=ConnectionStatus.live)
    assert account.cart_flow_id is None

    meta = FakeMeta()
    fixed = await _service(db, meta).repair_flows(account)

    assert set(fixed) == {"cart", "customize", "tracking"}
    assert account.cart_flow_id is not None
    assert account.customize_flow_id is not None
    assert account.tracking_flow_id is not None


async def test_repair_only_touches_what_is_missing(
    db, restaurant, make_account
):
    """⚠️ IDEMPOTENT, BECAUSE THE RECONCILER CALLS IT ON EVERY TICK. Reissuing
    a flow that already exists would churn Meta's API and repoint an id that
    live diners are mid-conversation with."""
    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.cart_flow_id = "already-here"
    account.customize_flow_id = "also-here"
    await db.commit()

    meta = FakeMeta()
    fixed = await _service(db, meta).repair_flows(account)

    assert fixed == ["tracking"]
    assert account.cart_flow_id == "already-here", "must not be repointed"
    assert len(meta.calls) == 1


async def test_an_account_with_everything_makes_no_api_call(
    db, restaurant, make_account
):
    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.cart_flow_id = "a"
    account.customize_flow_id = "b"
    account.tracking_flow_id = "c"
    await db.commit()

    meta = FakeMeta()

    assert await _service(db, meta).repair_flows(account) == []
    assert meta.calls == []


async def test_a_meta_failure_leaves_the_account_usable(
    db, restaurant, make_account
):
    """⚠️ RAISES NOTHING. The caller iterates tenants; one WABA that cannot
    hold flows must not stop the next tenant being repaired — and the
    restaurant keeps taking orders through the button cart meanwhile."""
    account = await make_account(restaurant, status=ConnectionStatus.live)

    fixed = await _service(db, FakeMeta(fail=True)).repair_flows(account)

    assert fixed == []
    assert account.cart_flow_id is None
    assert account.status is ConnectionStatus.live


async def test_a_validation_error_does_not_store_the_id(
    db, restaurant, make_account
):
    """⚠️ META ANSWERS 200 AND PUTS THE PROBLEM IN THE BODY. A broken layout is
    a success response and a flow that never renders, so storing that id would
    make the bot send a flow no diner can open — strictly worse than the button
    cart it replaced."""
    account = await make_account(restaurant, status=ConnectionStatus.live)

    meta = FakeMeta(validation_errors=[{"error": "INVALID_PROPERTY"}])
    fixed = await _service(db, meta).repair_flows(account)

    assert fixed == []
    assert account.cart_flow_id is None


async def test_an_unreadable_grant_is_skipped_not_crashed(
    db, restaurant, make_account
):
    account = await make_account(
        restaurant, status=ConnectionStatus.live, credentials=False
    )

    assert await _service(db, FakeMeta()).repair_flows(account) == []


# --------------------------------------------- why a flow was not sent, named


async def test_every_fallback_reason_is_counted(db, restaurant, make_account):
    """⚠️ THE SILENCE WAS THE BUG, NOT THE FALLBACK. Dropping to the button
    cart is correct behaviour for all of these; doing it without saying which
    one meant "the bot stopped using flows" had four possible causes and no way
    to tell them apart."""
    from app.chat.navigation import CartFlow
    from app.core.observability import FLOW_SKIPS

    def count(reason: str) -> float:
        return (
            FLOW_SKIPS.labels(flow="cart", reason=reason)._value.get()  # noqa: SLF001
        )

    account = await make_account(restaurant, status=ConnectionStatus.live)
    before = count("not_provisioned")

    assert await CartFlow(db).offer(account, restaurant, "919000000001") is None

    assert count("not_provisioned") == before + 1, "the fault case is named"


async def test_an_empty_cart_is_a_different_reason_from_a_missing_flow(
    db, restaurant, make_account
):
    """Only one of the four reasons is a fault. Sharing a label with the
    ordinary ones would make the alert useless."""
    from app.chat.navigation import CartFlow
    from app.core.observability import FLOW_SKIPS

    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.cart_flow_id = "flow-1"
    await db.commit()

    def count(reason: str) -> float:
        return (
            FLOW_SKIPS.labels(flow="cart", reason=reason)._value.get()  # noqa: SLF001
        )

    before = count("empty_cart")
    assert await CartFlow(db).offer(account, restaurant, "919000000002") is None

    assert count("empty_cart") == before + 1


async def test_a_missing_endpoint_skips_only_the_tracker(
    db, restaurant, make_account, monkeypatch
):
    """⚠️ A CONFIGURATION CAUSE, NOT AN API FAILURE, AND EASY TO MISREAD AS ONE.

    With `DELIVERY_CALLBACK_TOKEN` or `PUBLIC_BASE_URL` unset there is no URI to
    register, so the tracker is skipped deliberately — Meta validates the
    endpoint and a flow without one opens to an error. The cart and customize
    flows have no endpoint and are unaffected, which is what makes this look
    like "flows work except the tracker" rather than a provisioning fault.
    """
    from app.core.config import settings

    monkeypatch.setattr(settings, "delivery_callback_token", "")
    account = await make_account(restaurant, status=ConnectionStatus.live)

    fixed = await _service(db, FakeMeta()).repair_flows(account)

    assert set(fixed) == {"cart", "customize"}
    assert account.tracking_flow_id is None


# ----------------------------------------------- the loop that does it for you


async def test_the_reconciler_repairs_a_live_account_on_its_own(
    db, sessions, restaurant, make_account, monkeypatch
):
    """⚠️ THE WHOLE POINT. Before this, `POLLED` was
    `(link_sent, awaiting_meta)` — a live account was never revisited, so a null
    flow id was permanent. Nobody would ever run a repair they did not know they
    needed; the loop has to notice.
    """
    from app.onboarding import reconciler as mod
    from app.onboarding.reconciler import OnboardingReconciler

    account = await make_account(restaurant, status=ConnectionStatus.live)
    assert account.cart_flow_id is None

    meta = FakeMeta()
    monkeypatch.setattr(
        mod.OnboardingService, "_meta", lambda self: meta, raising=False
    )

    loop = OnboardingReconciler(sessions, provider=None)
    repaired = await loop.drain_once()

    await db.refresh(account)
    assert repaired >= 1
    assert account.cart_flow_id is not None, "the loop fixed it unprompted"


async def test_the_reconciler_backs_off_rather_than_hammering_meta(
    db, sessions, restaurant, make_account, monkeypatch
):
    """⚠️ A WABA THAT GENUINELY CANNOT HOLD FLOWS WOULD OTHERWISE BE RETRIED ON
    EVERY TICK, FOREVER — turning a repair into a rate-limit against Meta.
    `polled_at` is stamped whether or not the repair worked, and reuses the same
    cutoff the poll above it does.
    """
    from app.onboarding import reconciler as mod
    from app.onboarding.reconciler import OnboardingReconciler

    account = await make_account(restaurant, status=ConnectionStatus.live)
    meta = FakeMeta(fail=True)
    monkeypatch.setattr(
        mod.OnboardingService, "_meta", lambda self: meta, raising=False
    )

    loop = OnboardingReconciler(sessions, provider=None)
    await loop.drain_once()
    calls_after_first = len(meta.calls)
    await loop.drain_once()

    assert len(meta.calls) == calls_after_first, "the second tick backed off"
    await db.refresh(account)
    assert account.polled_at is not None


# ------------------------------------ why the repair never started, named


def _blocked(reason: str) -> float:
    from app.core.observability import FLOW_REPAIR_BLOCKED

    return FLOW_REPAIR_BLOCKED.labels(reason=reason)._value.get()  # noqa: SLF001


async def test_a_row_with_no_waba_id_says_so_instead_of_returning_silently(
    db, restaurant, make_account
):
    """⚠️ THE SECOND SILENCE, AND THE ONE §68 LEFT BEHIND.

    §68 named every reason a flow is not SENT and left `repair_flows` with a
    bare `return []` for a missing WABA id. On every dashboard that is
    indistinguishable from a repair that ran and was refused by Meta —
    `FLOWS_MISSING` sits at the same non-zero value either way — and the two
    need opposite responses: one is a broken row here, the other is Meta's
    answer. Nothing was logged and nothing was counted.
    """
    account = await make_account(
        restaurant, status=ConnectionStatus.live, waba_id=None
    )
    meta = FakeMeta()
    before = _blocked("no_waba_id")

    assert await _service(db, meta).repair_flows(account) == []

    assert _blocked("no_waba_id") == before + 1, "the reason is named"
    assert meta.calls == [], "nothing was put on the wire"


async def test_a_credential_bundle_without_an_access_token_is_its_own_reason(
    db, restaurant, make_account
):
    """A DIFFERENT FAULT FROM A MISSING WABA ID, and they are repaired
    differently — one is re-consent, the other is a row that never finished
    onboarding. Collapsing them into one counter would put both behind the same
    number again."""
    account = await make_account(
        restaurant, status=ConnectionStatus.live, access_token=""
    )
    meta = FakeMeta()
    before = _blocked("no_access_token")

    assert await _service(db, meta).repair_flows(account) == []

    assert _blocked("no_access_token") == before + 1
    assert meta.calls == []


async def test_a_row_with_no_credentials_yet_is_not_called_unreadable(
    db, restaurant, make_account
):
    """⚠️ A NULL COLUMN IS NOT A CORRUPT ONE, and `app/core/crypto.py` says so
    outright: `decrypt_json` returns an empty bundle for a null token because
    "a row that exists before onboarding has finished legitimately holds no
    credentials yet, and that is not the same failure as a key mismatch."

    So this lands on `no_access_token` — the honest reason — and reporting it
    as `credentials_unreadable` would send whoever reads the metric looking for
    a key rotation that never happened.
    """
    account = await make_account(
        restaurant, status=ConnectionStatus.live, credentials=False
    )
    before = _blocked("no_access_token")

    assert await _service(db, FakeMeta()).repair_flows(account) == []

    assert _blocked("no_access_token") == before + 1


async def test_ciphertext_that_will_not_decrypt_is_its_own_reason(
    db, restaurant, make_account
):
    """The key-mismatch case the branch above is careful not to claim. A
    rotated or wrong `whatsapp_credentials_key` is a deployment fault and needs
    a different repair from a row that never finished onboarding."""
    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.credentials_encrypted = "not-a-fernet-token"
    await db.commit()
    before = _blocked("credentials_unreadable")

    assert await _service(db, FakeMeta()).repair_flows(account) == []

    assert _blocked("credentials_unreadable") == before + 1


async def test_a_healthy_account_is_never_counted_as_blocked(
    db, restaurant, make_account
):
    """⚠️ THE COUNTER MUST STAY QUIET ON THE PATH THAT WORKS, or a sustained
    non-zero value stops meaning anything and the metric becomes noise."""
    account = await make_account(restaurant, status=ConnectionStatus.live)
    before = (
        _blocked("no_waba_id")
        + _blocked("no_access_token")
        + _blocked("credentials_unreadable")
    )

    assert await _service(db, FakeMeta()).repair_flows(account) != []

    after = (
        _blocked("no_waba_id")
        + _blocked("no_access_token")
        + _blocked("credentials_unreadable")
    )
    assert after == before
