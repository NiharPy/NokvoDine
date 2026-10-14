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

from datetime import UTC, datetime

import pytest

from app.models.whatsapp import ConnectionStatus

pytestmark = pytest.mark.asyncio


class FakeMeta:
    """Answers `ensure_order_flow` the way Meta does — 200 with a body."""

    def __init__(self, *, fail: bool = False, validation_errors=None) -> None:
        self.fail = fail
        self.validation_errors = validation_errors or []
        self.calls: list[str] = []
        self.keys: list[tuple[str, str]] = []
        self.repointed: list[tuple[str, str]] = []
        self.registered_endpoint: str | None = None
        #: What Meta says a flow this fake CREATES is. `ensure_order_flow`
        #: never publishes, so DRAFT is the only honest default.
        self.created_status = "DRAFT"
        #: Flow ids this fake was asked to publish, in order.
        self.published: list[str] = []

    async def flow_endpoint_of(self, flow_id, token):
        return self.registered_endpoint

    #: Whether Meta would accept a publish. False is the realistic failure —
    #: an unverified business or poor messaging quality — and §229 depends on
    #: that leaving the flow a DRAFT rather than raising.
    publishes = True

    async def publish_flow(self, flow_id, token):
        self.published.append(flow_id)
        return self.publishes

    #: What Meta says this flow's status is. DRAFT by default, because that is
    #: what `ensure_order_flow` creates and what a repoint is safe on.
    flow_status = "DRAFT"

    async def flow_state_of(self, flow_id, token):
        return self.flow_status, self.registered_endpoint

    async def set_flow_endpoint(self, flow_id, token, endpoint_uri):
        self.registered_endpoint = endpoint_uri
        self.repointed.append((flow_id, endpoint_uri))
        return True

    async def set_business_encryption(self, phone_number_id, token, public_pem):
        self.keys.append((phone_number_id, public_pem))
        return True

    async def business_encryption(self, phone_number_id, token):
        # No key held until one is uploaded — the production starting state.
        if not self.keys:
            return {"business_public_key": " ",
                    "business_public_key_signature_status": "MISMATCH"}
        return {"business_public_key_signature_status": "VALID"}

    async def ensure_order_flow(
        self, waba_id, token, name, flow_json, endpoint_uri=None
    ):
        # ⚠️ `endpoint_uri` IS ONLY PASSED FOR THE TRACKER, and it is the one
        # flow with a data-exchange endpoint. A fake that did not accept it
        # would fail the tracking case for the wrong reason.
        self.calls.append(name)
        if self.fail:
            raise RuntimeError("Meta said no")
        # ⚠️ **`status` IS PART OF THE ANSWER AND THIS FAKE USED TO OMIT IT
        # (§226).** The real `ensure_order_flow` reports DRAFT for a flow it
        # created, and `whatsapp_accounts.flow_status` — which decides
        # `mode: draft` per tenant — is written from exactly this key. A fake
        # that answers without it makes every provisioning path look like it
        # recorded nothing, which is the behaviour the tests are here to reject.
        return {
            "id": f"flow-{len(self.calls)}",
            "status": self.created_status,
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

    # ⚠️ **FOUR FLOWS PLUS THE KEY SINCE §233, NOT SEVEN.** The static cart,
    # checkout v2 and the dropdown menu are retired — unprovisioned, not
    # deleted — because a product with three fulfilment modes does not need
    # seven forms per WABA, and §232 proved what the extras cost: the three
    # that published on a fresh tenant were all legacy rungs, so its diners got
    # eight dropdowns and a two-screen cart instead of the designed form.
    assert set(fixed) == {"key", "customize", "tracking", "checkout_v3", "table"}
    assert account.cart_flow_id is None, "the static cart is retired (§233)"
    assert account.cart_flow_v2_id is None, "checkout v2 is retired (§233)"
    assert account.menu_flow_id is None, "the dropdown menu is retired (§233)"
    assert account.table_flow_id is not None
    assert account.cart_flow_v3_id is not None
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

    # "key" too: the account has flows but has never had an encryption key,
    # which is exactly the production state this feature was written for.
    assert set(fixed) == {"tracking", "key", "checkout_v3", "table"}
    assert account.cart_flow_id == "already-here", "must not be repointed"
    # ⚠️ THE CONSTANTS, NOT THE STRINGS. A flow's NAME IS ITS VERSION — bumping
    # it is how a published flow gets replaced, because Meta cannot update one —
    # so a test that hardcodes the current value fails on every legitimate bump
    # and teaches whoever hits it to edit the assertion rather than think.
    from app.chat import order_flow_v2 as v2
    from app.chat import order_flow_v3 as v3

    from app.chat import table_flow

    from app.chat import menu_picker

    # §233: v2 and the dropdown menu are retired, so neither is asked for.
    assert meta.calls == [
        "NOKVO Dine tracking", v3.NAME, table_flow.NAME,
    ], "only the ones that were missing"


async def test_an_account_with_everything_makes_no_api_call(
    db, restaurant, make_account
):
    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.cart_flow_id = "a"
    account.customize_flow_id = "b"
    account.tracking_flow_id = "c"
    account.flow_key_uploaded_at = datetime.now(UTC)
    account.cart_flow_v2_id = "d"
    account.cart_flow_v3_id = "e"
    # §191 added a fourth flow; an account without it IS missing one.
    account.table_flow_id = "f"
    account.menu_flow_id = "f-menu"
    await db.commit()

    meta = FakeMeta()

    assert await _service(db, meta).repair_flows(account) == []
    assert meta.calls == []
    assert meta.keys == []


async def test_a_meta_failure_leaves_the_account_usable(
    db, restaurant, make_account
):
    """⚠️ RAISES NOTHING. The caller iterates tenants; one WABA that cannot
    hold flows must not stop the next tenant being repaired — and the
    restaurant keeps taking orders through the button cart meanwhile."""
    account = await make_account(restaurant, status=ConnectionStatus.live)

    fixed = await _service(db, FakeMeta(fail=True)).repair_flows(account)

    # The key still lands — it is a different Meta call, and a WABA that cannot
    # hold flows can still hold a key. Nothing else is stored.
    assert set(fixed) == {"key"}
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

    assert set(fixed) == {"key"}, "the key is unaffected by a flow's layout"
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

    # ⚠️ `PUBLIC_BASE_URL`, NOT THE CALLBACK TOKEN. The token is per account and
    # minted by the repair itself now, so it can no longer be the thing that is
    # missing — the base url is what remains deployment-wide.
    monkeypatch.setattr(settings, "public_base_url", "")
    account = await make_account(restaurant, status=ConnectionStatus.live)

    fixed = await _service(db, FakeMeta()).repair_flows(account)

    # ⚠️ **AND THE MENU FLOW, WHICH NEEDS NO ENDPOINT EITHER (§231).** That is
    # the point of it as a rung: `terminal: true`, a `complete` footer, every
    # label baked into the send payload — so a deployment with no
    # `PUBLIC_BASE_URL` still gets a quantity form, where before it got a plain
    # category list.
    # §233: of the four provisioned flows, only `customize` needs no endpoint.
    assert set(fixed) == {"customize", "key"}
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
    assert account.cart_flow_v3_id is not None, "the loop fixed it unprompted"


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


# ------------------------------------------- the key that no number ever held


async def test_the_repair_registers_a_key_on_the_TENANT_number(
    db, restaurant, make_account
):
    """⚠️ THE BUG THIS WHOLE FEATURE EXISTS FOR.

    `app/flow_keys.py` uploaded to `settings.platform_phone_number_id`,
    hardcoded. Meta encrypts a Flow's payload with the key registered on the
    number the flow is SENT from — the restaurant's — so every tracker ever
    provisioned was undecryptable, on a number holding `" "` and `MISMATCH`.
    """
    account = await make_account(restaurant, status=ConnectionStatus.live)
    meta = FakeMeta()

    await _service(db, meta).repair_flows(account)

    assert meta.keys, "a key was uploaded"
    number, pem = meta.keys[0]
    assert number == account.phone_number_id, "the TENANT's number, not the platform's"
    assert pem.startswith("-----BEGIN PUBLIC KEY-----")
    assert account.flow_key_uploaded_at is not None


async def test_the_private_half_is_stored_encrypted_and_never_returned(
    db, restaurant, make_account
):
    """The half that must not travel. It goes in the Fernet bundle beside the
    access token; only the public half is ever handed to Meta."""
    from app.core import crypto

    account = await make_account(restaurant, status=ConnectionStatus.live)
    meta = FakeMeta()

    await _service(db, meta).repair_flows(account)

    bundle = crypto.decrypt_json(account.credentials_encrypted)
    assert bundle["flow_private_key"].startswith("-----BEGIN PRIVATE KEY-----")
    assert bundle["access_token"], "the existing bundle survives"
    _, uploaded = meta.keys[0]
    assert "PRIVATE" not in uploaded, "only the public half leaves"


async def test_each_tenant_gets_its_own_key_and_endpoint(
    db, restaurant, other_restaurant, make_account
):
    """⚠️ ONE KEY FOR EVERYBODY WAS THE OLD SHAPE, and it is what made a
    per-tenant endpoint impossible. Two restaurants must share neither."""
    from app.core import crypto

    a = await make_account(restaurant, status=ConnectionStatus.live)
    b = await make_account(other_restaurant, status=ConnectionStatus.live)

    await _service(db, FakeMeta()).repair_flows(a)
    await _service(db, FakeMeta()).repair_flows(b)

    assert a.flow_endpoint_token and b.flow_endpoint_token
    assert a.flow_endpoint_token != b.flow_endpoint_token
    key_a = crypto.decrypt_json(a.credentials_encrypted)["flow_private_key"]
    key_b = crypto.decrypt_json(b.credentials_encrypted)["flow_private_key"]
    assert key_a != key_b


async def test_an_account_holding_a_valid_key_is_not_reissued_one(
    db, restaurant, make_account
):
    """⚠️ REISSUING WOULD BREAK EVERY FLOW MID-CONVERSATION. Meta encrypts with
    whatever key it last accepted, so replacing one that is already VALID makes
    in-flight requests undecryptable — the rotation trap `flow_keys.py`'s
    docstring warned about, now enforced rather than described."""
    account = await make_account(restaurant, status=ConnectionStatus.live)
    meta = FakeMeta()
    await _service(db, meta).repair_flows(account)
    first = meta.keys[0]

    await _service(db, meta).repair_flows(account)

    assert meta.keys == [first], "no second upload"


async def test_the_tracker_endpoint_is_this_tenants_own(
    db, restaurant, make_account
):
    """Every restaurant pointed at one shared URL before this. A request
    arriving there named no tenant, which is why no per-tenant key was
    possible."""
    from app.onboarding.service import _tracking_endpoint

    account = await make_account(restaurant, status=ConnectionStatus.live)
    await _service(db, FakeMeta()).repair_flows(account)

    endpoint = _tracking_endpoint(account)
    assert account.flow_endpoint_token in endpoint


# ---------------------------------------- the alerts Meta was already sending


def _flows_envelope(value: dict) -> dict:
    return {
        "object": "whatsapp_business_account",
        "entry": [{"id": "waba-1", "changes": [{"field": "flows", "value": value}]}],
    }


async def test_a_flow_alert_is_recorded_and_logged_loudly(caplog):
    """⚠️ THE FIELD THAT WAS NOT SUBSCRIBED. `public-key-missing` and the
    signature-verification failure are reported here and nowhere else we own —
    so for months Meta was announcing the broken tracker to an app that had not
    asked to hear it."""
    import logging

    from app.api import webhooks
    from app.core.observability import FLOW_ALERTS

    def count(event: str) -> float:
        return FLOW_ALERTS.labels(event=event)._value.get()  # noqa: SLF001

    before = count("ENDPOINT_ERROR_RATE")
    with caplog.at_level(logging.ERROR):
        await webhooks.handle_flow_events(
            _flows_envelope(
                {
                    "event": "ENDPOINT_ERROR_RATE",
                    "flow_id": "1536258854490942",
                    "message": "public-key-signature-verification",
                    "error_rate": 1.0,
                }
            )
        )

    assert count("ENDPOINT_ERROR_RATE") == before + 1
    assert "public-key-signature-verification" in caplog.text


async def test_an_unrecognised_shape_still_reaches_a_human(caplog):
    """⚠️ THE `ECHO_KEY` LESSON, APPLIED BEFORE IT COSTS ANYTHING.

    Meta does not publish this payload's schema; the field names come from a
    third-party client. A handler that reached for keys that are not there
    would find nothing and say nothing — indistinguishable from "no alerts".
    The whole value is logged, so a wrong guess costs a scruffy line rather
    than another silent month.
    """
    import logging

    from app.api import webhooks

    with caplog.at_level(logging.ERROR):
        await webhooks.handle_flow_events(
            _flows_envelope({"something_meta_renamed": "public-key-missing"})
        )

    assert "public-key-missing" in caplog.text, "the payload survived the guess"


async def test_a_status_change_is_news_rather_than_an_alarm(caplog):
    """A DRAFT going PUBLISHED is not a fault, and logging it at ERROR would
    train whoever reads these to ignore them."""
    import logging

    from app.api import webhooks

    with caplog.at_level(logging.INFO):
        await webhooks.handle_flow_events(
            _flows_envelope(
                {
                    "event": "FLOW_STATUS_CHANGE",
                    "flow_id": "1426173412812830",
                    "old_status": "DRAFT",
                    "new_status": "PUBLISHED",
                }
            )
        )

    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
    assert "PUBLISHED" in caplog.text


async def test_an_envelope_with_no_flows_field_does_nothing(caplog):
    """This task runs on EVERY webhook, and almost none of them are its own."""
    import logging

    from app.api import webhooks

    with caplog.at_level(logging.INFO):
        await webhooks.handle_flow_events(
            {"entry": [{"changes": [{"field": "messages", "value": {}}]}]}
        )

    assert caplog.text == ""


# ------------------------------------------- the endpoint nothing could repair


async def test_a_tracker_pointing_somewhere_stale_is_repointed(
    db, restaurant, make_account
):
    """⚠️ THE CASE `repair_flows` STRUCTURALLY COULD NOT SEE, AND IT HAS NOW
    BITTEN THE SAME FLOW TWICE.

    `ensure_order_flow` passes `endpoint_uri` only when it CREATES, and the
    repair provisions only what is MISSING — a tracker whose id is set is not
    missing. So a flow registered against a dead ngrok tunnel, and later
    against the shared callback token that stopped resolving once endpoints
    became per tenant, stayed registered against it forever.
    """
    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.tracking_flow_id = "tracker-1"
    account.flow_endpoint_token = "this-tenants-token"
    account.flow_key_uploaded_at = datetime.now(UTC)
    account.cart_flow_id = "a"
    account.customize_flow_id = "b"
    account.cart_flow_v2_id = "d"
    account.cart_flow_v3_id = "e"
    # §191 added a fourth flow; an account without it IS missing one.
    account.table_flow_id = "f"
    account.menu_flow_id = "f-menu"
    await db.commit()

    meta = FakeMeta()
    meta.registered_endpoint = "https://dead-tunnel.ngrok-free.dev/api/webhooks/flows/shared"

    fixed = await _service(db, meta).repair_flows(account)

    assert fixed == [], "nothing was missing — and it still got repaired"
    assert meta.repointed, "the stale endpoint was corrected"
    _, new_uri = meta.repointed[0]
    assert "this-tenants-token" in new_uri


async def test_a_tracker_already_pointing_correctly_is_left_alone(
    db, restaurant, make_account
):
    """Safe on every tick: it reads Meta's value rather than assuming."""
    from app.onboarding.service import _tracking_endpoint

    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.tracking_flow_id = "tracker-1"
    account.flow_endpoint_token = "tok"
    account.flow_key_uploaded_at = datetime.now(UTC)
    account.cart_flow_id = "a"
    account.customize_flow_id = "b"
    account.cart_flow_v2_id = "d"
    account.cart_flow_v3_id = "e"
    # §191 added a fourth flow; an account without it IS missing one.
    account.table_flow_id = "f"
    account.menu_flow_id = "f-menu"
    await db.commit()

    meta = FakeMeta()
    meta.registered_endpoint = _tracking_endpoint(account)

    await _service(db, meta).repair_flows(account)

    assert meta.repointed == [], "no needless write to Meta"


async def test_the_reconciler_revisits_an_account_with_nothing_missing(
    db, sessions, restaurant, make_account, monkeypatch
):
    """⚠️ THE BUG THAT SHIPPED, AND THE THIRD OF ITS KIND.

    The repair selected only accounts with a null column. A tenant whose flow
    ids, endpoint token and key were all populated stopped matching, so
    `_repair_tracking_endpoint` never ran for the one account in production —
    its tracker kept pointing at a dead URL for hours after the fix deployed.
    Found by asking Meta, not by reading the code.

    A null column is state WE own and can be repaired once. A registered
    `endpoint_uri` is state META owns and drifts on its own, so it has to be
    re-read on a schedule.
    """
    from app.onboarding import reconciler as mod
    from app.onboarding.reconciler import OnboardingReconciler

    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.cart_flow_id = "a"
    account.customize_flow_id = "b"
    account.tracking_flow_id = "tracker-1"
    account.flow_endpoint_token = "this-tenants-token"
    account.flow_key_uploaded_at = datetime.now(UTC)
    account.cart_flow_v2_id = "d"
    account.cart_flow_v3_id = "e"
    # §191 added a fourth flow; an account without it IS missing one.
    account.table_flow_id = "f"
    account.menu_flow_id = "f-menu"
    await db.commit()

    meta = FakeMeta()
    meta.registered_endpoint = "https://stale.example/api/webhooks/flows/shared"
    monkeypatch.setattr(
        mod.OnboardingService, "_meta", lambda self: meta, raising=False
    )

    await OnboardingReconciler(sessions, provider=None).drain_once()

    assert meta.repointed, "a fully-populated account is still revisited"
    _, uri = meta.repointed[0]
    assert "this-tenants-token" in uri


# ------------------------------------------ replacing a flow that cannot change
#
# ⚠️ **A PUBLISHED FLOW CANNOT BE UPDATED, SO CHANGED JSON NEEDS A NEW OBJECT.**
# The only signal that one is needed is the stored id pointing at a flow which
# carries the PREVIOUS name — which is why `NAME` is the version and bumping it
# is the mechanism, not a label.
#
# v3 had this guard and v2 had a bare `if id: return`. The asymmetry meant a
# bump re-minted v3 and skipped v2 silently and forever: §143's consent ticks
# could have been written, merged, deployed and still never reached a diner.


async def test_a_renamed_checkout_flow_is_re_provisioned(
    db, restaurant, make_account, monkeypatch
):
    """Both halves of the checkout, not just the one that happened to work."""
    from app.chat import order_flow_v2 as v2
    from app.chat import order_flow_v3 as v3
    from app.onboarding import service as service_mod

    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.cart_flow_id = "already-here"
    account.customize_flow_id = "also-here"
    account.tracking_flow_id = "tracker"
    account.flow_key_uploaded_at = datetime.now(UTC)
    account.cart_flow_v2_id = "old-v2-object"
    account.cart_flow_v3_id = "old-v3-object"
    account.table_flow_id = "old-table-object"
    account.menu_flow_id = "old-table-object-menu"
    await db.commit()

    # Meta says neither stored id carries the current name any more — which is
    # what a version bump looks like from here.
    async def _named(acct, name, flow_id, flow_json=None, attr=None):
        return False

    monkeypatch.setattr(service_mod, "_flow_named", _named)
    # ⚠️ BOTH CHECKOUT FLOWS ARE ENDPOINT-BACKED, so provisioning is skipped
    # without a public base url — and the id is cleared BEFORE that check, which
    # would leave the tenant on the fallback rung with no replacement.
    from app.core.config import settings as _settings

    monkeypatch.setattr(_settings, "public_base_url", "https://dine.example")

    meta = FakeMeta()
    fixed = await _service(db, meta).repair_flows(account)

    from app.chat import table_flow

    assert set(fixed) >= {"checkout_v3", "table"}
    # ⚠️ **CART AND CUSTOMIZE JOINED THIS PASS IN §226.** They were absent for
    # the reason the pass exists to defeat — the id is set, therefore not
    # missing, therefore never looked at — and `cart_flow_id` is the least
    # gated flow in the product, so a drifted published object behind it
    # reaches every diner whose checkout falls past v2. The ORDER is the one
    # `repair_flows` calls them in.
    from app.onboarding.service import (
        CUSTOMIZE_FLOW_NAME,
        ORDER_FLOW_NAME,
        TRACKING_FLOW_NAME,
    )

    # ⚠️ **THE TRACKER JOINED THIS PASS IN §229** — the last flow still reached
    # only when its column was NULL, which is how restaurant 15's stayed DRAFT
    # and unrecorded after §224 demoted it. The ORDER is `repair_flows`' own.
    from app.chat import menu_picker

    # §233: the four provisioned flows, in `repair_flows`' own order.
    assert meta.calls == [
        v3.NAME, CUSTOMIZE_FLOW_NAME, TRACKING_FLOW_NAME, table_flow.NAME,
    ]
    # §233: v2 is retired, so a stale id on it is simply left alone — nothing
    # re-mints a flow nobody provisions.
    assert account.cart_flow_v2_id == "old-v2-object"
    assert account.cart_flow_v3_id != "old-v3-object"
    assert account.table_flow_id != "old-table-object"


async def test_a_flow_that_still_carries_its_name_is_left_alone(
    db, restaurant, make_account, monkeypatch
):
    """⚠️ THE EXPENSIVE MISTAKE IN THE OTHER DIRECTION. Re-minting a good flow
    abandons a PUBLISHED object nobody can get back, and every tenant would need
    repointing at the replacement."""
    from app.onboarding import service as service_mod

    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.cart_flow_id = "a"
    account.customize_flow_id = "b"
    account.tracking_flow_id = "c"
    account.flow_key_uploaded_at = datetime.now(UTC)
    account.cart_flow_v2_id = "good-v2"
    account.cart_flow_v3_id = "good-v3"
    account.table_flow_id = "good-table"
    account.menu_flow_id = "good-table-menu"
    await db.commit()

    async def _named(acct, name, flow_id, flow_json=None, attr=None):
        return True

    monkeypatch.setattr(service_mod, "_flow_named", _named)

    meta = FakeMeta()
    await _service(db, meta).repair_flows(account)

    assert meta.calls == []
    assert account.cart_flow_v2_id == "good-v2"
    assert account.cart_flow_v3_id == "good-v3"
    assert account.table_flow_id == "good-table"


# ------------------------------------------------- every flow is reachable by the tools
#
# ⚠️ MOVED TO `tests/channels/test_flows_cli.py`, which walks `flows.FLOWS`
# against the model. The version that lived here inspected the module's SOURCE
# for each column name and anchored its model filter on `_flow_id` — which does
# not match `cart_flow_v2_id`, so it could not see the two checkout flows this
# file's history is entirely about. A guard blind to what it guards reports
# green, which is worse than not having one.


# --------------------------------------------- published, live, and untracked
#
# ⚠️ **PRODUCTION, 2026-10-11, RESTAURANT 15 — THE ONLY TENANT.** Every flow
# name the code asks for existed on the WABA and was PUBLISHED; every column
# holding its id was NULL. Six flows provisioned, one usable: `NOKVO Dine table
# v2`, the only one the reconciler had created ITSELF as a draft, so its column
# was written before anybody published it.
#
# `ensure_order_flow` raised on a PUBLISHED name match, each `_provision_*`
# caught that into a `log.warning`, and the column stayed null — so the next
# tick asked the same question and got the same refusal. Permanent, and
# invisible: the symptom is `not_provisioned` on the send path, which reads as
# "this tenant was never set up".


class PublishedWaba(FakeMeta):
    """A WABA already holding a PUBLISHED flow under every name we ask for.

    ⚠️ **IT DRIVES THE REAL `ensure_order_flow`, NOT A STUB.** `FakeMeta` above
    answers with a fresh id for any name, which is the one shape that cannot
    reproduce this: the bug lives in the branch that decides what to do about an
    existing PUBLISHED object, so a fake that never has one tests nothing.
    """

    def __init__(self, names: tuple[str, ...]) -> None:
        super().__init__()
        #: name -> id of the flows ALREADY LIVE on this fake WABA. Named `live`
        #: rather than `published` because `FakeMeta.published` is the list of
        #: ids `publish_flow` was asked to publish — §229 — and the two are
        #: different facts.
        self.live = {name: f"live-{i}" for i, name in enumerate(names, 1)}
        self.writes: list[tuple[str, str]] = []

    def _provider(self, monkeypatch):
        from app.onboarding.meta import MetaOnboardingProvider

        monkeypatch.setattr(
            "app.core.config.settings.whatsapp_app_id", "1380264684311808"
        )
        monkeypatch.setattr("app.core.config.settings.whatsapp_app_secret", "s")
        provider = MetaOnboardingProvider()

        async def _request(method, path, **kwargs):
            if method == "GET" and path.endswith("/flows"):
                return {
                    "data": [
                        {"id": fid, "name": name, "status": "PUBLISHED"}
                        for name, fid in self.live.items()
                    ]
                }
            # ⚠️ **THE ASSET LISTING, BECAUSE ADOPTION VERIFIES NOW (§225).**
            # An empty list reads as "could not be read", which is deliberately
            # NOT "differs" — so these tests still adopt, and the flow they are
            # about (a live object whose id we lost) is still recovered.
            if method == "GET" and path.endswith("/assets"):
                return {"data": []}
            self.writes.append((method, path))
            return {"id": "newly-created"}

        provider._request = _request  # noqa: SLF001
        return provider

    def bind(self, monkeypatch) -> None:
        provider = self._provider(monkeypatch)

        async def _ensure(waba_id, token, name, flow_json, endpoint_uri=None):
            self.calls.append(name)
            return await provider.ensure_order_flow(
                waba_id, token, name, flow_json, endpoint_uri=endpoint_uri
            )

        self.ensure_order_flow = _ensure


async def test_published_flows_with_null_columns_are_recovered(
    db, restaurant, make_account, monkeypatch
):
    """⚠️ **THE OUTAGE, END TO END: SIX FLOWS LIVE, EVERY COLUMN NULL.**

    Before §223 this asserted nothing could be done. `ensure_order_flow` raised
    `OnboardingError(permanent=True)` on each name match, `repair_flows`
    reported "repaired nothing", and the tenant stayed on the chat path with no
    route back short of a hand-typed UPDATE against production.
    """
    from app.chat import order_flow_v2 as v2
    from app.chat import order_flow_v3 as v3
    from app.chat import table_flow
    from app.onboarding.service import (
        CUSTOMIZE_FLOW_NAME,
        ORDER_FLOW_NAME,
        TRACKING_FLOW_NAME,
    )

    account = await make_account(restaurant, status=ConnectionStatus.live)
    assert account.cart_flow_id is None, "production's starting state"

    meta = PublishedWaba(
        (
            ORDER_FLOW_NAME,
            CUSTOMIZE_FLOW_NAME,
            TRACKING_FLOW_NAME,
            v2.NAME,
            v3.NAME,
            table_flow.NAME,
        )
    )
    meta.bind(monkeypatch)

    fixed = await _service(db, meta).repair_flows(account)

    assert set(fixed) >= {
        "customize", "tracking", "checkout_v3", "table",
    }, f"every live flow must be recovered, got {fixed}"
    # The ids are Meta's own, not newly minted objects abandoning live ones.
    # §233: `cart_flow_id` is retired, so its live object stays unadopted —
    # recovery is for flows we still provision.
    assert account.cart_flow_id is None
    assert account.customize_flow_id == meta.live[CUSTOMIZE_FLOW_NAME]
    assert account.tracking_flow_id == meta.live[TRACKING_FLOW_NAME]
    assert account.cart_flow_v2_id is None, "retired, so not adopted either"
    assert account.cart_flow_v3_id == meta.live[v3.NAME]
    assert account.table_flow_id == meta.live[table_flow.NAME]


async def test_recovery_does_not_touch_a_single_published_flow(
    db, restaurant, make_account, monkeypatch
):
    """⚠️ **THE RULE THE OLD REFUSAL EXISTED TO KEEP, AND IT STILL HOLDS.**

    An edit returns a Flow to DRAFT, and a DRAFT renders only to numbers holding
    a role on the Meta app — so a reconciler that edited a live checkout would
    take every tenant out of service until somebody noticed and republished.
    Recovery reads the WABA listing and writes nothing.
    """
    from app.chat import menu_picker
    from app.chat import order_flow_v2 as v2
    from app.chat import order_flow_v3 as v3
    from app.chat import table_flow
    from app.onboarding.service import (
        CUSTOMIZE_FLOW_NAME,
        ORDER_FLOW_NAME,
        TRACKING_FLOW_NAME,
    )

    account = await make_account(restaurant, status=ConnectionStatus.live)
    meta = PublishedWaba(
        (
            ORDER_FLOW_NAME,
            CUSTOMIZE_FLOW_NAME,
            TRACKING_FLOW_NAME,
            v2.NAME,
            v3.NAME,
            table_flow.NAME,
            menu_picker.NAME,
        )
    )
    meta.bind(monkeypatch)

    await _service(db, meta).repair_flows(account)

    assert meta.writes == [], f"a published flow was written to: {meta.writes}"


async def test_a_name_with_no_published_flow_is_still_created(
    db, restaurant, make_account, monkeypatch
):
    """⚠️ ADOPTION MUST NOT HAVE BECOME "NEVER CREATE ANYTHING".

    A WABA holding some of our names and not others is the ordinary case — the
    one a version bump produces. The bumped name has no object yet and must get
    one, as a DRAFT, exactly as before.
    """
    from app.chat import table_flow
    from app.onboarding.service import ORDER_FLOW_NAME

    account = await make_account(restaurant, status=ConnectionStatus.live)
    # Everything published except the table flow, whose NAME has just moved on.
    meta = PublishedWaba((ORDER_FLOW_NAME,))
    meta.bind(monkeypatch)

    await _service(db, meta).repair_flows(account)

    # §233: the retired static cart is not adopted even though it is live on
    # the WABA; `customize` is the provisioned flow this asserts adoption for.
    assert account.cart_flow_id is None
    assert account.table_flow_id == "newly-created", "created"
    assert any(
        method == "POST" and path.endswith("/flows") for method, path in meta.writes
    ), f"the missing flow was never created: {meta.writes}"
    assert table_flow.NAME in meta.calls


# ------------------------------------------- a repoint must not demote a flow


async def test_a_published_tracker_is_not_repointed_into_draft(
    db, restaurant, make_account, monkeypatch, caplog
):
    """⚠️ **§223 BROKE THIS AND PRODUCTION SHOWED IT WITHIN THE MINUTE.**

    Repointing an endpoint is an EDIT, and Meta answers an edit by returning the
    Flow to DRAFT — which renders to nobody but role-holders. While a tracker's
    id could only have come from a CREATE, a stale endpoint always sat on a
    DRAFT and the question never arose. Adoption fills the column from a
    PUBLISHED object, so it arose immediately: restaurant 15's `NOKVO Dine
    tracking` went PUBLISHED → DRAFT on 2026-10-11 at 09:14Z, and the next
    `flow-published` run printed "will not open for a diner" against it.

    ⚠️ REFUSING LEAVES IT NO MORE BROKEN, which is the whole argument. A
    published tracker on a dead endpoint opens to an error; a DRAFT one cannot
    be opened at all and needs a deliberate republish to undo. A reconciler does
    not take a live object out of service to improve it.
    """
    import logging

    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.cart_flow_id = "a"
    account.customize_flow_id = "b"
    account.tracking_flow_id = "live-tracker"
    account.flow_key_uploaded_at = datetime.now(UTC)
    account.cart_flow_v2_id = "v2"
    account.cart_flow_v3_id = "v3"
    account.table_flow_id = "table"
    account.menu_flow_id = "table-menu"
    await db.commit()

    from app.onboarding import service as service_mod

    async def _named(acct, name, flow_id, flow_json=None, attr=None):
        return True

    monkeypatch.setattr(service_mod, "_flow_named", _named)

    meta = FakeMeta()
    meta.flow_status = "PUBLISHED"
    meta.registered_endpoint = "https://somewhere.else/api/webhooks/flows/old"

    with caplog.at_level(logging.ERROR):
        await _service(db, meta).repair_flows(account)

    assert meta.repointed == [], "a PUBLISHED flow was edited back into DRAFT"
    assert "NOT repointed" in caplog.text, "and nobody was told"
    # ⚠️ **THE REMEDY CHANGED IN §230 AND THE NEW ONE IS THE RIGHT ONE.** This
    # used to say `flows publish`, which is the second half of repoint-then-
    # republish — a sequence that takes a live flow out of service in between.
    # A NAME bump mints a NEW object, and `ensure_order_flow` passes
    # `endpoint_uri` when it CREATES, so the replacement is born correct and
    # §229 publishes it without the flow ever being unavailable.
    assert "bump its NAME" in caplog.text, "the refusal must name the remedy"

    # ⚠️ **ALL FOUR, WHICH IS §230.** The repair was written for the tracker by
    # name, and v2, v3 and the table flow are endpoint-backed too — so a stale
    # endpoint on any of them was invisible. Measured on restaurant 15: v2 and
    # v3 pointed at a retired token while the account's own had moved on.
    for attr in ("tracking_flow_id", "cart_flow_v3_id", "cart_flow_v2_id",
                 "table_flow_id"):
        assert attr in caplog.text, f"{attr}'s endpoint was never checked"


async def test_a_draft_tracker_is_still_repointed(
    db, restaurant, make_account, monkeypatch
):
    """⚠️ THE CASE THE GUARD MUST NOT SWALLOW. A dead ngrok tunnel and then a
    shared callback token both left a DRAFT tracker pointing nowhere, and
    repointing one is free — it is already out of service."""
    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.cart_flow_id = "a"
    account.customize_flow_id = "b"
    account.tracking_flow_id = "draft-tracker"
    account.flow_key_uploaded_at = datetime.now(UTC)
    account.cart_flow_v2_id = "v2"
    account.cart_flow_v3_id = "v3"
    account.table_flow_id = "table"
    account.menu_flow_id = "table-menu"
    await db.commit()

    from app.onboarding import service as service_mod

    async def _named(acct, name, flow_id, flow_json=None, attr=None):
        return True

    monkeypatch.setattr(service_mod, "_flow_named", _named)

    meta = FakeMeta()
    meta.flow_status = "DRAFT"
    meta.registered_endpoint = "https://somewhere.else/api/webhooks/flows/old"

    await _service(db, meta).repair_flows(account)

    assert [flow_id for flow_id, _ in meta.repointed] == ["draft-tracker"]


# ------------------------------------- the status is recorded, per tenant (§226)


async def test_provisioning_records_what_meta_said_the_status_is(
    db, restaurant, make_account, monkeypatch
):
    """⚠️ **RECORDED WHERE IT IS LEARNT, OR THE SEND PATH GUESSES.**

    `whatsapp_accounts.flow_status` is what decides `mode: draft` per tenant, and
    the moment Meta's answer is in hand is the only cheap moment to know it — the
    send path cannot call Graph. A freshly created flow is a DRAFT, so a tenant
    onboarded onto a deployment whose `ordering_table_flow_published` is true
    must come out of provisioning KNOWN to be a draft, not inheriting the flag.
    """
    account = await make_account(restaurant, status=ConnectionStatus.live)

    meta = FakeMeta()
    await _service(db, meta).repair_flows(account)

    assert account.flow_status, "nothing was recorded"
    # ⚠️ **PUBLISHED, NOT DRAFT, SINCE §229.** `FakeMeta` answers a CREATE the
    # way Meta does — a new object, DRAFT — and `_autopublish` then publishes
    # it, which is what makes "onboarded" mean "working". The DRAFT case is
    # pinned by the two tests below, where publishing is off or refused.
    assert account.flow_status.get("table_flow_id") == "PUBLISHED"
    assert account.flow_status.get("cart_flow_v3_id") == "PUBLISHED"
    assert account.table_flow_id in meta.published


async def test_adoption_records_published_so_the_send_stops_saying_draft(
    db, restaurant, make_account, monkeypatch
):
    """The §223 case: a live object whose id we lost. Recovering the id without
    recording that it is PUBLISHED would leave a published flow being sent with
    `mode: draft` on any deployment whose flag is false — delivered to nobody
    but role-holders, silently."""
    from app.chat import menu_picker
    from app.chat import order_flow_v2 as v2
    from app.chat import order_flow_v3 as v3
    from app.chat import table_flow
    from app.onboarding.service import (
        CUSTOMIZE_FLOW_NAME,
        ORDER_FLOW_NAME,
        TRACKING_FLOW_NAME,
    )

    account = await make_account(restaurant, status=ConnectionStatus.live)
    meta = PublishedWaba(
        (
            ORDER_FLOW_NAME, CUSTOMIZE_FLOW_NAME, TRACKING_FLOW_NAME,
            v2.NAME, v3.NAME, table_flow.NAME,
        )
    )
    meta.bind(monkeypatch)

    await _service(db, meta).repair_flows(account)

    from app.chat.flow_publish import published_flow

    assert account.flow_status.get("table_flow_id") == "PUBLISHED"
    assert published_flow(account, "table_flow_id", default=False) is True


async def test_a_replaced_flow_sheds_the_old_objects_status(
    db, restaurant, make_account, monkeypatch
):
    """⚠️ A NAME BUMP MINTS A NEW OBJECT AND IT STARTS AS A DRAFT. Carrying
    PUBLISHED forward from the flow it replaces is the loud failure: the send
    says published, Meta says draft, and nothing reaches the table."""
    from app.onboarding import service as service_mod

    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.table_flow_id = "the-old-published-one"
    account.flow_status = {"table_flow_id": "PUBLISHED"}
    await db.commit()

    async def _named(acct, name, flow_id, flow_json=None, attr=None):
        return False  # the stored id carries the PREVIOUS name

    monkeypatch.setattr(service_mod, "_flow_named", _named)
    from app.core.config import settings as _settings

    monkeypatch.setattr(_settings, "public_base_url", "https://dine.example")

    # ⚠️ AUTOPUBLISH OFF, so the replacement's own status is observable. With
    # it on, §229 publishes the new object immediately and both the old and the
    # new status read PUBLISHED — which cannot distinguish "inherited" from
    # "earned", and inheriting is what this test exists to reject.
    from app.core.config import settings as _s

    monkeypatch.setattr(_s, "flows_autopublish", False)

    meta = FakeMeta()
    await _service(db, meta).repair_flows(account)

    assert account.table_flow_id != "the-old-published-one"
    assert account.flow_status.get("table_flow_id") == "DRAFT", (
        "the replacement inherited the status of the flow it replaced"
    )
    assert meta.published == [], "nothing is published with the switch off"


# ------------------------------------------- publishing, automatically (§229)


async def test_a_refused_publish_leaves_a_draft_and_does_not_raise(
    db, restaurant, make_account, caplog
):
    """⚠️ **THIS IS THE WHOLE LICENCE FOR PUBLISHING AUTOMATICALLY.**

    Publishing needs a verified business and healthy messaging quality, neither
    of which this code can assert, so Meta will sometimes refuse. The refusal
    must leave the flow a DRAFT and finish the onboarding — and since §228 a
    DRAFT is DECLINED rather than sent, so the diner gets the conversational
    path instead of a card that does nothing. The worst case of §229 is the
    behaviour that existed before it.
    """
    import logging

    account = await make_account(restaurant, status=ConnectionStatus.live)
    meta = FakeMeta()
    meta.publishes = False

    with caplog.at_level(logging.INFO):
        fixed = await _service(db, meta).repair_flows(account)

    assert fixed, "the onboarding still completed"
    assert account.table_flow_id is not None, "the flow was still provisioned"
    assert account.flow_status.get("table_flow_id") == "DRAFT"

    from app.chat.flow_publish import known_draft

    assert known_draft(account, "table_flow_id") is True, (
        "a refused publish must be visible to the send path, which declines it"
    )
    # ⚠️ **THE LEVEL AND THE WORDING MOVED IN §234.** This pinned "Meta refused
    # to publish" at ERROR, and a first refusal on an endpoint-backed flow turns
    # out to be the NORMAL case — Meta health-checks the endpoint first. What
    # must survive is that the refusal is recorded and the flow stays a draft,
    # which is what the assertions above check.
    assert "not published yet" in caplog.text
    assert "the next tick retries" in caplog.text


async def test_an_existing_draft_is_published_on_a_later_tick(
    db, restaurant, make_account, monkeypatch
):
    """⚠️ **THE CASE PROVISIONING CANNOT REACH, AND RESTAURANT 15 IS IT.**

    Publishing at create time covers every tenant onboarded from here on. It
    does nothing for the ones already here: their flows exist, so no provisioner
    creates anything, and a DRAFT among them would sit forever. §224 left
    restaurant 15's tracker exactly there — demoted by an endpoint repoint,
    unrecorded, and still being sent with `draft=False` for Meta to refuse.

    The sweep runs after every provisioner, so it acts on what `_flow_named`
    just observed.
    """
    from app.onboarding import service as service_mod

    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.cart_flow_id = "a"
    account.customize_flow_id = "b"
    account.tracking_flow_id = "the-demoted-tracker"
    account.flow_key_uploaded_at = datetime.now(UTC)
    account.cart_flow_v2_id = "v2"
    account.cart_flow_v3_id = "v3"
    account.table_flow_id = "table"
    account.menu_flow_id = "table-menu"
    await db.commit()

    # Meta says every stored id still carries our name, and the tracker is a
    # DRAFT — which is what `_flow_named` records on its way past.
    async def _named(acct, name, flow_id, flow_json=None, attr=None):
        from app.chat.flow_publish import record_flow_status

        record_flow_status(
            acct, attr,
            "DRAFT" if attr == "tracking_flow_id" else "PUBLISHED",
        )
        return True

    monkeypatch.setattr(service_mod, "_flow_named", _named)

    meta = FakeMeta()
    await _service(db, meta).repair_flows(account)

    assert meta.published == ["the-demoted-tracker"], (
        f"only the draft should be published, got {meta.published}"
    )
    assert account.flow_status.get("tracking_flow_id") == "PUBLISHED"


async def test_the_sweep_never_touches_a_flow_nobody_has_looked_at(
    db, restaurant, make_account, monkeypatch
):
    """⚠️ UNRECORDED IS NOT DRAFT, here as everywhere. Publishing is close to
    one-way; doing it to a flow whose state we have never read would be acting
    on a guess."""
    from app.onboarding import service as service_mod

    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.cart_flow_id = "a"
    account.customize_flow_id = "b"
    account.tracking_flow_id = "c"
    account.flow_key_uploaded_at = datetime.now(UTC)
    account.cart_flow_v2_id = "v2"
    account.cart_flow_v3_id = "v3"
    account.table_flow_id = "table"
    account.menu_flow_id = "table-menu"
    account.flow_status = None
    await db.commit()

    async def _named(acct, name, flow_id, flow_json=None, attr=None):
        return True  # answers the name, records nothing

    monkeypatch.setattr(service_mod, "_flow_named", _named)

    meta = FakeMeta()
    await _service(db, meta).repair_flows(account)

    assert meta.published == [], "published a flow on no evidence"


# --------------------------------- onboarding must prepare what it provisions


def test_both_provisioning_paths_mint_the_endpoint_token():
    """⚠️ **THE BUG A LIVE ONBOARDING FOUND, AND THE SHAPE OF IT (§232).**

    Four of the seven flows pass an `endpoint_uri`, and `_tracking_endpoint`
    returns None unless the account holds a `flow_endpoint_token` — so those
    four SKIP without one. `repair_flows` minted it inline; `activate()` never
    did. Restaurant 16 went live on 2026-10-13 with the three static flows
    published and `tracking`, `checkout_v2`, `checkout_v3` and `table` all NULL.

    The hourly reconciler covered for it, which is why tests passed and nothing
    looked wrong: `repair_flows` mints the token, then provisions the four. The
    cost was a delay nobody could see rather than a permanent gap — and on the
    one path a human watches, the onboarding, it looked like a failure.

    ⚠️ THIS READS THE SOURCE because the alternative is driving the whole
    `activate()` path — Meta probe, registration, subscription read-back — for a
    single assignment. What matters is that neither path open-codes it, since an
    inline copy is what drifted: the comment explaining why the token must come
    first was written INSIDE the repair path, about the repair path, while the
    onboarding path kept the bug.
    """
    import inspect

    from app.onboarding import service as service_mod

    source = inspect.getsource(service_mod)
    assert source.count("flow_endpoint_token = secrets.token_urlsafe") == 1, (
        "the mint must have exactly one definition"
    )

    activate = inspect.getsource(service_mod.OnboardingService.activate)
    repair = inspect.getsource(service_mod.OnboardingService.repair_flows)
    for name, body in (("activate", activate), ("repair_flows", repair)):
        assert "_ensure_flow_endpoint_token(account)" in body, (
            f"{name} provisions endpoint-backed flows without preparing the token"
        )


async def test_an_account_with_no_token_still_gets_the_endpoint_backed_flows(
    db, restaurant, make_account
):
    """The behaviour the §232 fix exists for, through the path that can be run.

    ⚠️ A NULL `flow_endpoint_token` IS THE STATE EVERY FRESH ACCOUNT IS IN.
    Nothing creates one at insert, so "no token" is not an edge case — it is
    what a restaurant looks like the moment it is connected.
    """
    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.flow_endpoint_token = None
    await db.commit()

    fixed = await _service(db, FakeMeta()).repair_flows(account)

    assert account.flow_endpoint_token, "nothing minted the token"
    assert account.tracking_flow_id is not None
    assert account.cart_flow_v3_id is not None
    assert account.table_flow_id is not None
    assert {"tracking", "checkout_v3", "table"} <= set(fixed)


# ------------------------------------- what a restaurant is given, and why (§233)


def test_a_restaurant_is_given_four_flows_and_the_retired_three_are_named():
    """⚠️ **SEVEN FLOWS FOR THREE FULFILMENT MODES IS HOW §223–§232 HAPPENED.**

    Seven objects per WABA to drift, publish, point at an endpoint and keep in
    step with the code. §232 measured what the extras cost: a fresh tenant
    without its endpoint token got the three flows that need no endpoint — and
    all three were LEGACY rungs, so restaurant 16's diners were shown eight
    dropdowns and a two-screen cart instead of the designed form.

    What a restaurant is given now maps onto what it sells:

      checkout_v3  delivery (ADDRESS) and takeaway (COLLECT), and the menu
      table        dine-in
      tracking     "where is my food", after the order
      customize    a dish's questions on the chat path

    ⚠️ RETIRED IS UNPROVISIONED, NOT DELETED. The three keep their columns,
    their send paths and their tests; the columns stay NULL and every reader
    already treats that as "use the surface below". Putting a name back in
    `PROVISIONED` is the whole of undoing it.
    """
    from app.onboarding.service import PROVISIONED

    assert [name for name, _ in PROVISIONED] == [
        "key", "customize", "tracking", "checkout_v3", "table",
    ]
    attrs = {attr for _, attr in PROVISIONED}
    for retired in ("cart_flow_id", "cart_flow_v2_id", "menu_flow_id"):
        assert retired not in attrs, f"{retired} is retired (§233)"


def test_activate_provisions_exactly_the_set_it_should():
    """⚠️ **`activate()` NAMES ITS PROVISIONERS INSTEAD OF WALKING THE LIST, AND
    THAT IS WHY §232 HAPPENED.** It is a hand-written sequence, so it can fall
    out of step with `PROVISIONED` — which is exactly how a fresh onboarding
    came to skip four flows while the repair path provisioned them.

    ⚠️ `repair_flows` NEEDS NO SUCH CHECK: it walks `PROVISIONED` and
    `test_a_live_account_missing_every_flow_is_repaired` asserts the full set it
    reports, which proves every name is dispatched. Reading its `elif` chain
    here would only pin the shape of the chain — `tracking` is its `else`, so a
    naive source check fails on a correct implementation.
    """
    import inspect

    from app.onboarding.service import OnboardingService

    activate = inspect.getsource(OnboardingService.activate)
    for method in (
        "_provision_flow_key", "_provision_customize_flow",
        "_provision_tracking_flow", "_provision_order_flow_v3",
        "_provision_table_flow",
    ):
        assert method in activate, f"activate() never calls {method}"
    for retired in (
        "_provision_order_flow(", "_provision_order_flow_v2",
        "_provision_menu_flow",
    ):
        assert retired not in activate, f"activate() still calls {retired} (§233)"


# ------------------------------- what a refusal says, and who it blames (§234)


async def test_a_first_refusal_on_an_endpoint_backed_flow_is_not_an_error(
    db, restaurant, make_account, caplog
):
    """⚠️ **EVERY ONBOARDING LOGGED THREE EXPECTED ERRORS, WHICH IS HOW A REAL
    ONE BECOMES INVISIBLE.**

    Meta health-checks a data-exchange endpoint asynchronously and will not
    publish until it has, so a flow created seconds ago is refused as a matter
    of course. Measured on restaurant 17 on 2026-10-14: `tracking`,
    `checkout_v3` and `table` all came back DRAFT, and the same three published
    on a retry fifteen minutes later with no code change. `customize` published
    first time, because a static flow has no endpoint to check.

    The sweep retries them on the next tick, so this is a wait rather than a
    fault — and a log level is how that gets said.
    """
    import logging

    account = await make_account(restaurant, status=ConnectionStatus.live)
    meta = FakeMeta()
    meta.publishes = False

    with caplog.at_level(logging.INFO):
        await _service(db, meta).repair_flows(account)

    errors = [r for r in caplog.records if r.levelno >= logging.ERROR]
    blamed = [r.getMessage() for r in errors if "table_flow_id" in r.getMessage()]
    assert not blamed, f"an expected first refusal was logged as an error: {blamed}"
    assert "health-checks the endpoint first" in caplog.text, (
        "and the wait must be said out loud, or it reads as silence"
    )


async def test_a_refusal_on_the_sweeps_retry_is_an_error(
    db, restaurant, make_account, monkeypatch, caplog
):
    """⚠️ THE OTHER HALF: BY THE SWEEP'S TURN THERE IS NO EXCUSE. The flow was
    recorded as a draft on an earlier tick, so Meta has had time for its health
    check. A refusal then is a real fault and must not be filed under "waiting"
    — that is the noise the level split exists to avoid in both directions."""
    import logging

    from app.onboarding import service as service_mod

    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.cart_flow_v3_id = "an-older-draft"
    account.customize_flow_id = "c"
    account.tracking_flow_id = "t"
    account.table_flow_id = "tb"
    account.flow_key_uploaded_at = datetime.now(UTC)
    account.flow_status = {"cart_flow_v3_id": "DRAFT"}
    await db.commit()

    async def _named(acct, name, flow_id, flow_json=None, attr=None):
        return True  # every stored id still carries its name

    monkeypatch.setattr(service_mod, "_flow_named", _named)

    meta = FakeMeta()
    meta.publishes = False

    with caplog.at_level(logging.INFO):
        await _service(db, meta).repair_flows(account)

    assert any(
        r.levelno >= logging.ERROR and "cart_flow_v3_id" in r.getMessage()
        for r in caplog.records
    ), "a refusal on the retry was not raised to ERROR"


async def test_the_refusal_carries_metas_own_words():
    """⚠️ **`publish_flow` RETURNED A BARE BOOL AND THE REASON WAS DISCARDED.**

    §229 could only say "Meta refused to publish" — true, unactionable, and
    identical for every cause. Working out why restaurant 17's flows were
    refused took an experiment rather than a read, which is the thing this
    repository keeps writing down as the expensive mistake.
    """
    import inspect

    from app.onboarding.meta import MetaOnboardingProvider

    source = inspect.getsource(MetaOnboardingProvider.publish_flow)
    assert "raise OnboardingError" in source, "a bool cannot carry a reason"
    assert "did not publish flow" in source


# --------------------------- the five-minute publish retry (§236)


async def test_a_fresh_account_is_skipped_by_the_hourly_repair(
    db, restaurant, make_account
):
    """⚠️ **THE BACKOFF SKIPS EXACTLY THE ACCOUNT THAT NEEDS IT.**

    `_repair_flows` is gated on `polled_at` an hour back, and a freshly promoted
    account has `polled_at` stamped seconds ago by its own `activate()`. So the
    tenant whose three endpoint-backed flows are still drafts is the one the
    sweep is guaranteed to pass over — which is why restaurant 17 stayed in
    drafts until somebody ran the repair by hand.
    """
    from datetime import timedelta

    from app.onboarding.reconciler import REPAIR_INTERVAL, OnboardingReconciler

    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.polled_at = datetime.now(UTC)
    await db.commit()

    loop = OnboardingReconciler(lambda: None, provider=None)
    cutoff = datetime.now(UTC) - REPAIR_INTERVAL
    looked_at = await loop._repair_flows(  # noqa: SLF001
        db, _service(db, FakeMeta()), cutoff
    )

    assert looked_at == 0, "a just-polled account is inside the hourly backoff"
    assert REPAIR_INTERVAL == timedelta(hours=1)


async def test_the_publish_pass_retries_a_draft_the_hourly_sweep_cannot_reach(
    db, restaurant, make_account, monkeypatch
):
    """⚠️ **THE POINT OF §236.** Same freshly-polled account, so the hourly
    repair skips it — and the publish pass picks it up anyway, because it runs
    on its own clock rather than on `polled_at`."""
    from app.onboarding import service as service_mod
    from app.onboarding.reconciler import OnboardingReconciler

    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.polled_at = datetime.now(UTC)
    account.cart_flow_v3_id = "a-draft"
    account.customize_flow_id = "c"
    account.tracking_flow_id = "t"
    account.table_flow_id = "tb"
    account.flow_key_uploaded_at = datetime.now(UTC)
    account.flow_status = {"cart_flow_v3_id": "DRAFT"}
    await db.commit()

    async def _named(acct, name, flow_id, flow_json=None, attr=None):
        return True

    monkeypatch.setattr(service_mod, "_flow_named", _named)

    meta = FakeMeta()
    loop = OnboardingReconciler(lambda: None, provider=None)
    looked_at = await loop._publish_drafts(db, _service(db, meta))  # noqa: SLF001

    assert looked_at == 1, "the waiting account was not picked up"
    assert "a-draft" in meta.published
    assert account.flow_status.get("cart_flow_v3_id") == "PUBLISHED"


async def test_the_publish_pass_does_nothing_when_everything_is_published(
    db, restaurant, make_account
):
    """⚠️ IT HAS TO COST NOTHING IN THE STEADY STATE, which is every tenant
    most of the time. The set it works on empties itself — each success removes
    a row — so a healthy deployment pays one indexed query and no Graph call."""
    from app.onboarding.reconciler import OnboardingReconciler

    account = await make_account(restaurant, status=ConnectionStatus.live)
    account.flow_status = {
        "cart_flow_v3_id": "PUBLISHED", "table_flow_id": "PUBLISHED",
    }
    await db.commit()

    meta = FakeMeta()
    loop = OnboardingReconciler(lambda: None, provider=None)
    looked_at = await loop._publish_drafts(db, _service(db, meta))  # noqa: SLF001

    assert looked_at == 0
    assert meta.published == [], "it called Meta about nothing"
    assert meta.calls == []


def test_the_retry_is_five_minutes_and_not_the_repair_backoff():
    """⚠️ TWO DIFFERENT QUESTIONS, TWO DIFFERENT NUMBERS. The hour protects Meta
    from a WABA that cannot hold flows, where failure is the steady state. Five
    minutes serves a publish that §234 measured as expected, short-lived and
    known to clear — the case where a long backoff is simply a delay."""
    from datetime import timedelta

    from app.onboarding.reconciler import PUBLISH_RETRY_INTERVAL, REPAIR_INTERVAL

    assert PUBLISH_RETRY_INTERVAL == timedelta(minutes=5)
    assert PUBLISH_RETRY_INTERVAL < REPAIR_INTERVAL
