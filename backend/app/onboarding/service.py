"""The onboarding state machine, and the only place connections are written.

Every status change goes through `_transition`, which writes the row and an
audit event in the same transaction. That is not bookkeeping discipline for its
own sake: a connection controls a restaurant's ability to talk to its own
customers, and "we moved you and it went fine" cannot be established after the
fact from a mutable status column.

THE PROMOTION RULE, which is the one thing in this file to get right:

    An account becomes `live` only when the provider reports a WABA and a
    phone number AND our inbound subscription reads back as ours.

Both halves are required. Meta identity without a verified subscription is an
account that looks connected in the console and drops every message a diner
sends — README §2's first trap, which cost hours once because a saved callback
URL in a dashboard is not evidence that deliveries arrive.
"""

from __future__ import annotations

import logging
import secrets
from dataclasses import dataclass
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.channels import registry, routing
from app.core import crypto
from app.chat.flow_publish import forget_flow_status, record_flow_status
from app.core.config import settings
from app.models.restaurant import Restaurant
from app.models.whatsapp import (
    ChannelProvider,
    ConnectionStatus,
    WhatsAppAccount,
    WhatsAppAccountEvent,
)
from app.onboarding.gupshup import GupshupOnboardingProvider
from app.onboarding.meta import MetaOnboardingProvider
from app.onboarding.provider import OnboardingError, OnboardingProvider, ProviderState

log = logging.getLogger("nokvo.onboarding")

#: The name NOKVO's order flow carries on every tenant's WABA. Matching by NAME
#: rather than by stored id is what makes provisioning idempotent across a
#: reconnect: the id changes when a WABA is replaced, the name does not, and a
#: second flow called the same thing is how a WABA ends up with two.
#:
#: ⚠️ **BUMPED TO MINT A REPLACEMENT FOR A DRIFTED PUBLISHED OBJECT (§230).**
#: `diagnose flow-published` measured restaurant 15's live object against this
#: definition and reported "THE PUBLISHED JSON IS NOT WHAT THIS CODE BUILDS".
#: A published flow cannot be corrected in place — the edit that would fix it
#: returns it to DRAFT (§224) — so §225 refuses to adopt a drifted one and
#: leaves the column null, which costs the tenant this rung of the ladder. The
#: name IS the version: bumping it is how a replacement gets minted, and §229
#: publishes that replacement on its own.
ORDER_FLOW_NAME = "NOKVO Dine order static v2"

#: The flow that asks a dish's customization questions. A separate flow, and
#: therefore a separate name and a separate id — see
#: `whatsapp_accounts.customize_flow_id`.
CUSTOMIZE_FLOW_NAME = "NOKVO Dine customize"

#: The third flow: the diner's order tracker, with a feedback form behind it.
#: Named like its siblings so a WABA's flow list reads as one product.
TRACKING_FLOW_NAME = "NOKVO Dine tracking"


def _tracking_endpoint(account: WhatsAppAccount) -> str | None:
    """Where Meta calls when a diner opens THIS TENANT's tracker.

    ⚠️ PER ACCOUNT, AND IT USED TO BE ONE URL FOR EVERYONE. Every restaurant's
    flow pointed at `/api/webhooks/flows/{DELIVERY_CALLBACK_TOKEN}` — one
    platform-wide secret — so an arriving request named no tenant, and a
    request that names no tenant cannot have its private key chosen. Meta says
    the same thing from the other side: Solution Partners should "use a
    dedicated endpoint and an encryption key pair for each WABA".

    Returns None when the base url or the account's token is missing, which
    makes provisioning skip the tracker rather than register a URI that 503s.
    """
    from app.core.config import settings

    base = (settings.public_base_url or "").rstrip("/")
    if not base or not account.flow_endpoint_token:
        return None
    return f"{base}/api/webhooks/flows/{account.flow_endpoint_token}"


#: The flows a restaurant is provisioned with, and why each one earns its place.
#:
#: ⚠️ **FOUR, NOT SEVEN, AND THE OTHER THREE ARE RETIRED (§233).** Seven flows
#: per WABA is how §223–§232 happened: seven objects to drift, publish, point at
#: an endpoint and keep in step with the code, for a product with three
#: fulfilment modes. Worse, when §232 left a fresh tenant without its
#: endpoint-backed flows, the three that DID publish were all legacy rungs — so
#: restaurant 16's diners got an eight-dropdown page and a two-screen cart
#: instead of the designed form, which is what prompted this.
#:
#:   `checkout_v3`  delivery (ADDRESS) and takeaway (COLLECT), and the menu:
#:                  SECTIONS -> ITEMS -> CART -> OPTIONS -> ADDRESS/COLLECT
#:                  -> CONFIRM. The whole order in one form.
#:   `table`        dine-in. Its own SECTIONS -> ITEMS -> CART, because a table
#:                  builds a shared cart rather than pricing one built in chat.
#:   `tracking`     after the order: "where is my food", inside WhatsApp.
#:   `customize`    a dish's questions on the CHAT path. v3 asks them on its
#:                  own OPTIONS screen, so this is only reached when v3 cannot
#:                  be sent and the diner taps a dish from the category list.
#:
#: ⚠️ **RETIRED MEANS UNPROVISIONED, NOT DELETED.** `cart_flow_id` (the static
#: two-screen cart), `cart_flow_v2_id` (the previous checkout) and
#: `menu_flow_id` (eight dropdowns a page) keep their columns, their send paths
#: and their tests. The columns simply stay NULL, every reader already treats
#: that as "use the surface below" and counts it — so the ladder degrades to
#: fast checkout and the button cart, which `app/api/webhooks.py` argues is the
#: better fallback anyway: "the static flow cannot [show the saved address], so
#: it would ask a returning diner to type an address they have already given
#: us". Putting a name back in this tuple is the whole of undoing it.
#:
#: ⚠️ AND `flows.FLOWS` STILL LISTS ALL SEVEN. That is the vocabulary `flows
#: status` reports in and `flows publish` acts on — an operator must still be
#: able to SEE a legacy id and publish one deliberately. This tuple is about
#: what gets created automatically; that one is about what can be talked about.
PROVISIONED: tuple[tuple[str, str], ...] = (
    ("key", "flow_key_uploaded_at"),
    ("customize", "customize_flow_id"),
    ("tracking", "tracking_flow_id"),
    ("checkout_v3", "cart_flow_v3_id"),
    ("table", "table_flow_id"),
)


def _ensure_flow_endpoint_token(account) -> None:
    """Give this account its own Flow endpoint path if it has none.

    ⚠️ **THIS WAS INLINE IN `repair_flows` AND `activate()` DID NOT HAVE IT,
    WHICH COST A LIVE ONBOARDING ITS FOUR ENDPOINT-BACKED FLOWS (§232).**
    `_tracking_endpoint` returns None without this token, and every provisioner
    that passes an `endpoint_uri` skips when it does — so restaurant 16 went
    live on 2026-10-13 with the three STATIC flows published and `tracking`,
    `checkout_v2`, `checkout_v3` and `table` all NULL.

    ⚠️ **AND THE COMMENT THAT USED TO SIT HERE PREDICTED IT EXACTLY**: "an
    account without one is simply given one — and `_tracking_endpoint` returns
    None until it has, which would otherwise skip the tracker forever". It was
    written about the repair path, in the repair path, while the onboarding path
    kept the bug. Being a shared function is the whole fix: a prerequisite that
    each caller has to remember is one a caller will forget.

    Needs no network call and nothing can refuse it, so there is no failure mode
    to report — an account either had one or now does.
    """
    if not account.flow_endpoint_token:
        account.flow_endpoint_token = secrets.token_urlsafe(24)


async def _flow_named(
    account,
    name: str,
    flow_id: str,
    flow_json: dict | None = None,
    attr: str | None = None,
) -> bool:
    """Whether `flow_id` is still the flow this code builds and calls `name`.

    Answers True when it cannot ask — an unreadable credential or an
    unreachable Graph must not cause a perfectly good flow to be re-minted,
    which is the one failure mode worse than a stale id.

    ⚠️ **THE NAME WAS NEVER ENOUGH, AND §223 PROVED IT THE EXPENSIVE WAY
    (§226).** This asked Meta one question — does the stored id still carry our
    name — on the strength of the rule that the name IS the version. Production
    holds three flows that carry their current name with JSON this code does not
    build, so a name match let a drifted PUBLISHED object stay recorded, and
    `_provision_*`'s early return then meant nothing ever looked again.

    That was survivable while a drifted id could only arrive by someone editing
    a flow in the Builder. §223 made it arrivable by adoption, and §225's
    verification only runs at adoption time — so the id recorded before it
    shipped would have stayed forever. Pass `flow_json` and the question becomes
    the one a caller actually needs answered.

    ⚠️ **FALSE HERE IS NOT "DELETE IT", IT IS "LOOK AGAIN".** The caller nulls
    the column and calls `ensure_order_flow`, which UPDATES a drifted DRAFT in
    place and refuses a drifted PUBLISHED one (§225) — leaving the column null,
    which is the honest representation of a flow that cannot work and what the
    ladder's lower rungs are for.
    """
    from app.core.crypto import CredentialsUnavailable, decrypt_json

    try:
        token = decrypt_json(account.credentials_encrypted).get("access_token")
    except (CredentialsUnavailable, Exception):  # noqa: BLE001
        return True
    if not token:
        return True

    import httpx

    from app.channels.meta import GRAPH_VERSION

    try:
        async with httpx.AsyncClient(timeout=15.0) as http:
            response = await http.get(
                f"https://graph.facebook.com/{GRAPH_VERSION}/{flow_id}",
                params={"fields": "name,status"},
                headers={"Authorization": f"Bearer {token}"},
            )
    except Exception:  # noqa: BLE001
        return True
    if response.status_code != 200:
        return True
    answer = response.json() or {}
    # ⚠️ **RECORDED HERE BECAUSE THIS IS THE ONLY PLACE THAT ASKS (§229).**
    # `whatsapp_accounts.flow_status` is written by the provisioners, and a
    # healthy flow never reaches one — it early-returns on the line below. So
    # every flow that simply WORKS stayed unrecorded, `flows status` said
    # "status not recorded" for all of them, §228's decline could never fire,
    # and nothing could find a DRAFT to publish. One extra field on a Graph
    # call this function already makes closes all three.
    if attr:
        record_flow_status(account, attr, answer.get("status"))
    if answer.get("name") != name:
        return False
    if flow_json is None:
        return True

    # ⚠️ ONE EXTRA READ, ON A LOOP THAT RUNS HOURLY, AND ONLY FOR A FLOW WE
    # ALREADY HOLD AN ID FOR. The alternative is the state this exists to end:
    # a recorded id for a form that will not render, invisible because the id
    # is set — §68's shape, which this repository has now paid for five times.
    from app.onboarding.meta import MetaOnboardingProvider

    try:
        published = await MetaOnboardingProvider().published_flow_json(
            flow_id, token
        )
    except Exception:  # noqa: BLE001 — unreadable is not differs
        return True
    if published is None:
        return True
    if published == flow_json:
        return True
    log.warning(
        "restaurant %s: flow %s still named %r but its JSON is not what this "
        "code builds — looking again",
        account.restaurant_id, flow_id, name,
    )
    return False


def _repair_blocked(reason: str, restaurant_id: int | None) -> None:
    """Record that the flow repair could not even be attempted, and why.

    ⚠️ ONE FUNCTION SO THE REASONS STAY A CLOSED SET — the same discipline
    `app/chat/navigation.py:_flow_skipped` applies to the send path, and for
    the same reason: ad-hoc `return`s are how "why is it not using flows"
    becomes unanswerable again.
    """
    from app.core.observability import FLOW_REPAIR_BLOCKED

    FLOW_REPAIR_BLOCKED.labels(reason=reason).inc()
    log.warning(
        "restaurant %s: flow repair could not start: %s", restaurant_id, reason
    )


def provider_for(name: ChannelProvider) -> OnboardingProvider:
    if name is ChannelProvider.gupshup:
        return GupshupOnboardingProvider()
    return MetaOnboardingProvider()


def _now() -> datetime:
    return datetime.now(UTC)


class PhoneNumberTaken(OnboardingError):
    """This number is already connected to a different restaurant.

    `whatsapp_accounts.phone_number_id` is UNIQUE because it is the inbound
    ROUTING KEY — `routing.resolve_tenant` looks a message up by it, so two
    restaurants sharing one number would mean a diner's order reaching whichever
    row was found first. Named rather than left to the IntegrityError so the
    console can say which restaurant already holds it.
    """

    def __init__(self, phone_number_id: str, restaurant_id: int) -> None:
        self.phone_number_id = phone_number_id
        self.restaurant_id = restaurant_id
        super().__init__(
            f"WhatsApp number {phone_number_id} is already connected to "
            f"restaurant {restaurant_id}.",
            permanent=True,
        )


@dataclass(frozen=True, slots=True)
class Grant:
    """What an Embedded Signup popup actually yielded, once verified.

    Every field here was DERIVED from the token, not read from the browser.
    The popup hands the console a `waba_id` and a `phone_number_id` too, and
    those are only ever cross-checks — see `MetaOnboardingProvider.inspect_token`.
    """

    access_token: str
    waba_id: str
    phone_number_id: str

    # The app-scoped id of whoever completed the popup — the restaurant owner,
    # since the whole flow is a rep handing them the laptop to sign in as
    # themselves. Read from the SAME `debug_token` reply the WABA came from, so
    # it costs no extra call and carries the same authority.
    #
    # This is what makes the owner's console account possible without inventing
    # a credential for them: it is the same app-scoped namespace
    # `app/identity/facebook.py` reads at sign-in, because it is the same Meta
    # app. Empty when the grant names no user, which is not a person NOKVO can
    # give a console to.
    owner_facebook_user_id: str = ""


class OnboardingService:
    """Connect a restaurant, and drive it to `live`."""

    def __init__(
        self,
        db: AsyncSession,
        provider: OnboardingProvider | None = None,
        meta: MetaOnboardingProvider | None = None,
    ):
        self._db = db
        self._override = provider
        self._meta_override = meta

    def _provider(self, account: WhatsAppAccount) -> OnboardingProvider:
        return self._override or provider_for(account.provider)

    def _meta(self) -> MetaOnboardingProvider:
        """Meta's client, injected separately from `OnboardingProvider`.

        `MetaOnboardingProvider` deliberately does not implement that ABC —
        the ABC was drawn around Gupshup, where NOKVO creates a per-tenant app
        and mints a signup link, and Meta has neither. Forcing one interface
        over both would have meant a `create_tenant_app` that creates nothing.
        Two fields, two shapes, no pretence.
        """
        return self._meta_override or MetaOnboardingProvider()

    # ------------------------------------------------------------ transitions
    async def _transition(
        self,
        account: WhatsAppAccount,
        to_status: ConnectionStatus,
        *,
        actor: str,
        detail: dict | None = None,
        to_provider: ChannelProvider | None = None,
    ) -> None:
        """Move an account, and record that it moved. Never one without the other."""
        from_status = account.status
        from_provider = account.provider

        account.status = to_status
        if to_provider is not None:
            account.provider = to_provider
        account.updated_at = _now()

        self._db.add(
            WhatsAppAccountEvent(
                account_id=account.id,
                restaurant_id=account.restaurant_id,
                from_status=from_status.value if from_status else None,
                to_status=to_status.value,
                from_provider=from_provider.value if from_provider else None,
                to_provider=(to_provider or from_provider).value,
                actor=actor,
                detail=detail,
            )
        )

        # A cached channel or tenant mapping that outlives a transition routes
        # live traffic by stale rules. Invalidated here rather than left to
        # callers, because "the caller remembers" is how a cutover produces a
        # window where messages go to the old provider.
        registry.invalidate(account.restaurant_id)
        routing.invalidate(account.phone_number_id)

    # ---------------------------------------------------------------- reading
    async def get(self, restaurant_id: int) -> WhatsAppAccount | None:
        return (
            await self._db.execute(
                select(WhatsAppAccount).where(
                    WhatsAppAccount.restaurant_id == restaurant_id
                )
            )
        ).scalar_one_or_none()

    # --------------------------------------------------------------- onboard
    #
    # THREE STEPS, SPLIT WHERE THE FAILURES DIFFER.
    #
    # `connect()` used to live here: it created a Gupshup app, minted a signup
    # link and mailed the merchant into a browser. Embedded Signup inverts
    # that — the owner completes Meta's popup on the rep's screen FIRST, and
    # the server is handed a short-lived, single-use `code` afterwards.
    #
    # Spending that code and then losing the result is not recoverable by
    # retrying, which is why these are three methods and not one:
    #
    #   exchange()  talks to Meta, touches no database
    #   attach()    writes, commits nothing — the caller owns the transaction
    #   activate()  subscribes, registers, polls, promotes
    #
    # The seam between `attach` and `activate` is the important one. Once
    # `attach` has been committed the token is durable, so anything that goes
    # wrong afterwards leaves a RESUMABLE restaurant rather than a consumed
    # grant with nothing to show for it. `activate` is also what `retry` calls,
    # with no second popup.

    async def exchange(
        self,
        code: str,
        *,
        waba_hint: str | None = None,
        phone_hint: str | None = None,
    ) -> Grant:
        """Turn a signup code into a verified grant. No database, no writes.

        Nothing is persisted until this has succeeded, so an abandoned popup
        or a refused grant leaves no restaurant behind at all.
        """
        meta = self._meta()
        if not meta.configured:
            raise OnboardingError(
                "Embedded Signup is not configured — set WHATSAPP_APP_ID and "
                "WHATSAPP_APP_SECRET.",
                permanent=True,
            )

        token = await meta.exchange_code(code)
        # DERIVED from the grant, never taken from the browser. The machine
        # running the popup belongs to a NOKVO rep and the WABA belongs to
        # somebody else in the room.
        #
        # One `debug_token` call, two answers: which business was granted, and
        # who granted it. The second is the owner's console identity.
        described = await meta.inspect_token(token)
        waba_id = meta.select_waba(described, waba_hint)

        state = await meta.poll_status(waba_id, token)
        phone_number_id = state.phone_number_id
        if phone_hint and state.phone_number_id != phone_hint:
            # The popup named a different number than the WABA reports. Refuse
            # rather than pick: the unique constraint on `phone_number_id`
            # would otherwise block the right number later, permanently.
            raise OnboardingError(
                f"the signup reported number {phone_hint} but the account "
                f"carries {state.phone_number_id}",
                permanent=True,
            )
        if not phone_number_id:
            raise OnboardingError(
                "this WhatsApp Business Account has no phone number yet",
                permanent=True,
            )

        return Grant(
            access_token=token,
            waba_id=waba_id,
            phone_number_id=phone_number_id,
            owner_facebook_user_id=described.user_id,
        )

    async def attach(
        self, restaurant: Restaurant, grant: Grant, *, actor: str
    ) -> WhatsAppAccount:
        """Bind the grant to a restaurant. Stages rows; DOES NOT COMMIT.

        The caller owns the transaction so the restaurant and its connection
        land together — a restaurant with no WABA cannot take an order, and
        this product has no use for one.
        """
        if not crypto.configured():
            raise OnboardingError(
                "whatsapp_credentials_key is unset — refusing to store a "
                "provider token in the clear.",
                permanent=True,
            )

        clash = (
            await self._db.execute(
                select(WhatsAppAccount).where(
                    WhatsAppAccount.phone_number_id == grant.phone_number_id
                )
            )
        ).scalar_one_or_none()
        if clash is not None and clash.restaurant_id != restaurant.id:
            # Checked before the insert so this is an explainable refusal
            # rather than an IntegrityError surfacing as a 500.
            raise PhoneNumberTaken(grant.phone_number_id, clash.restaurant_id)

        account = WhatsAppAccount(
            restaurant_id=restaurant.id,
            provider=ChannelProvider.meta_cloud,
            status=ConnectionStatus.pending,
            waba_id=grant.waba_id,
            phone_number_id=grant.phone_number_id,
            credentials_encrypted=crypto.encrypt_json(
                {
                    "access_token": grant.access_token,
                    # The number's two-step PIN. Stored because losing it means
                    # the number can never be re-registered or moved.
                    "register_pin": f"{secrets.randbelow(1_000_000):06d}",
                }
            ),
        )
        self._db.add(account)
        await self._db.flush()

        await self._transition(
            account,
            ConnectionStatus.pending,
            actor=actor,
            detail={"waba_id": grant.waba_id, "signup": "embedded"},
        )
        return account

    async def activate(self, account: WhatsAppAccount, *, actor: str):
        """Subscribe, register, poll, and promote. Commits.

        Also the `retry` path: the token is already stored, so a restaurant
        stranded by a failure here can be finished without a second popup.
        """
        meta = self._meta()
        creds = crypto.decrypt_json(account.credentials_encrypted)
        token = creds.get("access_token") or ""
        if not (token and account.waba_id and account.phone_number_id):
            raise OnboardingError(
                "this connection has no stored grant — it needs a fresh signup.",
                permanent=True,
            )

        # SUBSCRIBE BEFORE REGISTERING. A registered number can receive
        # immediately, and Meta does not replay messages delivered while
        # nobody was subscribed to the WABA.
        verified = await meta.ensure_subscription(account.waba_id, token)
        account.subscribed_at = _now()
        if verified:
            account.subscription_verified_at = _now()

        # WHICH KIND OF NUMBER IS THIS? Asked BEFORE registering, because the
        # answer decides whether registering is the right thing to do at all.
        # Derived from Meta rather than from the popup's flag — the browser is
        # told which path the owner took and the browser is not evidence.
        probe = await meta.poll_status(account.waba_id, token)
        if probe.platform_type:
            account.platform_type = probe.platform_type
            await self._db.commit()

        if account.on_business_app:
            # COEXISTENCE. The number is still live on the restaurant's own
            # WhatsApp Business app, which means it is ALREADY registered —
            # `register` would fail on a number the handset still owns, and
            # succeeding would be worse, since it would take the number away
            # from the person running their business on it.
            log.info(
                "restaurant %s is on the WhatsApp Business app (%s); "
                "skipping registration",
                account.restaurant_id, account.platform_type,
            )
        else:
            try:
                await meta.register_phone(
                    account.phone_number_id, token,
                    creds.get("register_pin") or "000000",
                )
            except OnboardingError as exc:
                # A number already carrying a two-step PIN we do not know
                # cannot be registered by us. Recorded, not fatal — it may
                # already be registered, which `poll_status` below will show.
                account.last_error = str(exc)[:500]
                log.warning(
                    "restaurant %s: register refused (%s)",
                    account.restaurant_id, exc,
                )

        previous_phone_id = account.phone_number_id
        account.polled_at = _now()
        state = await meta.poll_status(account.waba_id, token)
        self._apply(account, state)
        account.last_provider_state = state.raw or None

        if not (state.complete and state.healthy and verified):
            # THE PROMOTION RULE, unchanged. Identity is not enough — the
            # subscription must read back as ours, or this goes live and
            # silently drops every message a diner sends.
            if not verified:
                account.last_error = (
                    "the WABA is linked but our inbound subscription does not "
                    "read back as ours — not promoting to live"
                )
                log.error(
                    "restaurant %s: refusing to promote, subscription unverified",
                    account.restaurant_id,
                )
            await self._commit(previous_phone_id, account)
            return account

        account.last_error = None
        account.went_live_at = _now()
        # ⚠️ **THE ENDPOINT TOKEN BEFORE ANYTHING, AND ITS ABSENCE HERE COST A
        # LIVE ONBOARDING FOUR FLOWS (§232).** Four of the seven below pass an
        # `endpoint_uri` and skip without one, so a fresh tenant went live with
        # only the three static forms. `repair_flows` had always done this; this
        # path never had, and the hourly reconciler was quietly covering for it.
        _ensure_flow_endpoint_token(account)
        # ⚠️ THE KEY FIRST. The tracker is registered against an endpoint that
        # cannot answer until the number holds a public key — see
        # `_provision_flow_key`.
        await self._provision_flow_key(account, meta, token)
        # §233: four flows, for three fulfilment modes plus the tracker. The
        # static cart, checkout v2 and the dropdown menu are retired — see
        # `PROVISIONED`, which is the one place that decides this.
        await self._provision_customize_flow(account, meta, token)
        await self._provision_tracking_flow(account, meta, token)
        await self._provision_order_flow_v3(account, meta, token)
        await self._provision_table_flow(account, meta, token)
        await self._provision_marketing_templates(account, meta, token)
        await self._transition(
            account,
            ConnectionStatus.live,
            actor=actor,
            detail={
                "waba_id": account.waba_id,
                "phone_number_id": account.phone_number_id,
                "portable": account.is_portable,
            },
        )
        log.info(
            "restaurant %s is live on meta_cloud (%s)",
            account.restaurant_id, account.display_phone_number,
        )
        await self._commit(previous_phone_id, account)
        return account

    # ------------------------------------------------------- the order flow
    async def _provision_marketing_templates(
        self, account: WhatsAppAccount, meta, token: str
    ) -> None:
        """Submit the three marketing shapes on this WABA. Never raises.

        ⚠️ **SUBMITTED HERE BECAUSE OF THE REVIEW QUEUE, NOT BECAUSE IT IS
        NEEDED HERE.** Meta reviews marketing templates by hand and takes hours
        to days. Submitting at the moment a restaurant first wants to send a
        campaign would mean their first campaign is the slowest one they ever
        run — so the clock starts the day they go live, and by the time anyone
        opens the Marketing page the answer is usually already in.

        ⚠️ AND IT PROVISIONS NOTHING A RESTAURANT PAYS FOR. A PENDING or even
        REJECTED template costs nobody anything; it is a row saying where we
        got to. Going live must not fail for it, which is why the whole thing
        is inside a `try` — the same position `_provision_tracking_flow` takes
        for a flow that cannot be registered.
        """
        from app.marketing.service import ensure_templates

        try:
            await ensure_templates(self._db, account.restaurant_id)
        except Exception:  # noqa: BLE001 — going live must not depend on this
            log.exception(
                "restaurant %s: marketing templates could not be submitted; "
                "the Marketing page will show them as missing",
                account.restaurant_id,
            )

    async def repair_flows(self, account: WhatsAppAccount) -> list[str]:
        """Provision any flow this LIVE account is missing. Returns what it fixed.

        ⚠️ THIS EXISTS BECAUSE PROVISIONING WAS ONE-SHOT AND FAILURE WAS
        PERMANENT. `activate()` calls the three `_provision_*` methods once,
        best-effort — each catches its own exception, logs a warning and moves
        on, because a flow that will not build must never block a restaurant
        from going live. That trade is right. What was missing is the other
        half: `POLLED` is `(link_sent, awaiting_meta)`, so **a live account is
        never looked at again**, and an id that came back null stayed null
        forever. The visible symptom was "the bot stopped using flows", with
        nothing anywhere connecting it to a Meta call that failed weeks earlier.

        Idempotent by construction: each `_provision_*` returns immediately if
        its id is already set, so this is safe to call on every tick.

        ⚠️ RAISES NOTHING. The caller is a background loop iterating tenants,
        and one WABA that cannot hold flows must not stop the next tenant being
        repaired.
        """
        # ⚠️ THE ENDPOINT TOKEN BEFORE ANY FLOW THAT NEEDS ONE. Shared with
        # `activate()` since §232, which is where NOT sharing it was measured.
        _ensure_flow_endpoint_token(account)

        # ⚠️ **FROM `PROVISIONED`, NOT RETYPED (§233).** This list was written
        # out by hand and the cost is the whole of §223's opening: three
        # separate occurrences of the flow set drifting, each silent because
        # the id was stored. One tuple decides what a restaurant gets; this
        # reads it, and narrowing the set is a one-line edit there.
        missing = [
            name
            for name, attr in PROVISIONED
            if not getattr(account, attr, None)
        ]

        # ⚠️ **THERE IS NO "NOTHING IS MISSING" SHORTCUT ANY MORE, AND THAT
        # COMMENT HAS NOW BEEN WRITTEN THREE TIMES.** It previously read "NOT A
        # RETURN ANY MORE" directly above `return []` — the early return had
        # been reintroduced under the note explaining why it must not be.
        #
        # The cost was exact: everything below this point that exists to catch a
        # blind spot invisible to `missing` — the stale tracker endpoint, and
        # the checkout flows whose NAME has moved on — was unreachable for every
        # account that has all its ids, which is every account in production.
        # §143's consent ticks could have been merged, deployed, and never
        # reached a single diner.
        #
        # The empty loop below costs nothing when `missing` is empty;
        # `_repair_flow_endpoints` and the two checkout provisioners then run
        # as their own comments promise. `_repair_endpoint_only` is gone with
        # it: a lighter duplicate of a path that now always runs is a second
        # definition waiting to drift.

        try:
            creds = crypto.decrypt_json(account.credentials_encrypted)
        except Exception:  # noqa: BLE001 — an unreadable grant is not fixable here
            _repair_blocked("credentials_unreadable", account.restaurant_id)
            return []

        # ⚠️ TWO REASONS, NAMED SEPARATELY, AND NEITHER USED TO SAY ANYTHING.
        # This was one bare `return []`. §68 closed the silence on why a flow is
        # not SENT and left the repair itself mute, so a tenant whose repair
        # could never START looked identical on every dashboard to one whose
        # repair kept failing against Meta — `FLOWS_MISSING` pinned at the same
        # non-zero value either way, with no log line and no counter between
        # them. The distinction is the whole diagnosis: a failed repair is
        # Meta's answer, a blocked one is this row.
        token = creds.get("access_token") or ""
        if not token:
            _repair_blocked("no_access_token", account.restaurant_id)
            return []
        if not account.waba_id:
            _repair_blocked("no_waba_id", account.restaurant_id)
            return []

        meta = self._meta()
        # ⚠️ **THREE PARALLEL TUPLES, AND §191 FOUND OUT WHAT THAT COSTS.**
        # `before`, `after` and the name tuple below have to stay the same
        # length and the same order; adding a fourth flow to the `missing` table
        # above and forgetting these made `repair_flows` provision the table
        # flow and then report that it had fixed nothing — which is precisely
        # how an operator concludes a deploy did not take. The `strict=True` on
        # the zip catches a LENGTH mismatch; it cannot catch a missing pair.
        # ⚠️ **ONE COMPREHENSION EACH INSTEAD OF THREE PARALLEL TUPLES
        # (§233).** `before`, `after` and the name list had to stay the same
        # length and the same order, and the comment that used to sit here
        # recorded what that cost: adding a flow and forgetting one of them made
        # `repair_flows` provision it and then report that it had fixed nothing.
        # `strict=True` caught a length mismatch and could never catch a missing
        # PAIR. Read from `PROVISIONED` and there are no pairs to mismatch.
        before = tuple(getattr(account, attr, None) for _, attr in PROVISIONED)
        # ⚠️ THE KEY BEFORE THE TRACKER, whatever order `missing` was built in.
        # A tracker registered against an endpoint whose number holds no key is
        # a flow that exists and cannot be opened.
        for name in sorted(missing, key=lambda n: 0 if n == "key" else 1):
            try:
                if name == "key":
                    await self._provision_flow_key(account, meta, token)
                elif name == "customize":
                    await self._provision_customize_flow(account, meta, token)
                elif name == "checkout_v3":
                    await self._provision_order_flow_v3(account, meta, token)
                elif name == "table":
                    await self._provision_table_flow(account, meta, token)
                else:
                    await self._provision_tracking_flow(account, meta, token)
            except Exception:  # noqa: BLE001
                log.exception(
                    "restaurant %s: %s flow repair failed",
                    account.restaurant_id, name,
                )

        # ⚠️ RUNS WHETHER OR NOT ANYTHING WAS MISSING. A stale endpoint is
        # invisible to the `missing` list by construction — the flow id is set.
        await self._repair_flow_endpoints(account, meta, token)
        # Same reasoning, same blind spot: a checkout flow whose NAME has moved
        # on is set, therefore not missing, therefore never looked at.
        #
        # ⚠️ **v2 WAS MISSING FROM THIS PAIR AND v3 WAS NOT.** The comment above
        # describes both and only one was written, so a version bump re-minted
        # v3 and skipped v2 silently and forever — §143's consent ticks could
        # have been merged, deployed, and never reached a single diner. The
        # guard inside each provisioner is what decides; this is what lets it
        # be asked at all.
        await self._provision_order_flow_v3(account, meta, token)
        # ⚠️ **THE TWO STATIC FLOWS WERE NEVER IN THIS PASS, AND ONE OF THEM IS
        # THE LEAST GATED FLOW IN THE PRODUCT (§226).** `cart_flow_id` is
        # checked by nothing but `CartFlow.offer` finding it non-null, so a
        # drifted published object behind it reaches every diner whose checkout
        # falls past v2 — which, for a tenant outside the pilot list, is every
        # diner. It was invisible here for exactly the reason the comment above
        # names: the id is set, therefore not missing, therefore never looked
        # at. §223 recorded a drifted one and §225's verification only runs at
        # adoption time, so without this the id it recorded would have stayed.
        #
        # Each provisioner is guarded by `_flow_named`, which compares the JSON
        # now, so the cost of being here is one Graph read per flow per hour and
        # the benefit is that drift stops being permanent.
        await self._provision_customize_flow(account, meta, token)
        # ⚠️ **AND THE TRACKER, WHICH WAS THE LAST FLOW NOT IN THIS PASS
        # (§229).** It was reached only when its column was NULL — the exact
        # blind spot the comments above describe — so a tracker that existed was
        # never looked at again. That is how restaurant 15's stayed DRAFT and
        # invisible after §224 demoted it: nothing recorded its status, so
        # §228's decline could not fire and it kept being sent with
        # `draft=False` for Meta to refuse.
        await self._provision_tracking_flow(account, meta, token)
        # Same blind spot, same remedy: the table flow has a NAME too, and a
        # bumped one is set, therefore not missing, therefore never looked at.
        await self._provision_table_flow(account, meta, token)

        # ⚠️ **PUBLISH WHAT IS STILL A DRAFT, EVERY TICK (§229).** Provisioning
        # publishes a flow it just created, which covers every tenant onboarded
        # from here on. It does not cover the ones already here: their flows
        # exist, so no provisioner creates anything, and a DRAFT among them
        # would sit forever — restaurant 15's tracker is exactly that, left
        # DRAFT by §224's endpoint repoint.
        #
        # Safe for the same reason the create path is: a refusal leaves it a
        # DRAFT, §228 declines a DRAFT, and the ladder runs. And it cannot touch
        # a flow nobody has looked at — `flow_status` is only written by a
        # provisioner or by `_flow_named`, both of which have just run.
        if settings.flows_autopublish:
            # §233: what we provision, not every column `flows.FLOWS` can
            # name. A retired flow records no status, so this was already inert
            # for them — scoping it says so rather than relying on it.
            #
            # ⚠️ **AND ONLY FLOWS THAT EXISTED WHEN THIS CALL STARTED (§234).**
            # The sweep runs in the same call as the provisioners, so without
            # this it re-attempted whatever they had just failed to publish —
            # one tick, two attempts, and the second logged as a real fault
            # because it is not a "first attempt". A flow minted on this tick
            # has had its one try; Meta's endpoint health check needs longer
            # than the microseconds between the two calls.
            started_with = {
                attr: value for (_, attr), value in zip(PROVISIONED, before)
            }
            for _, attr in PROVISIONED:
                flow_id = getattr(account, attr, None)
                recorded = (account.flow_status or {}).get(attr)
                if not (flow_id and recorded is not None and recorded != "PUBLISHED"):
                    continue
                if flow_id != started_with.get(attr):
                    continue  # minted on this tick; its provisioner just tried
                # ⚠️ NOT A FIRST ATTEMPT. This flow was recorded as a draft on
                # an earlier tick, so Meta has had time to health-check its
                # endpoint — a refusal here has no excuse and says so.
                await self._autopublish(
                    account, meta, token, attr, flow_id, first_attempt=False,
                )

        after = tuple(getattr(account, attr, None) for _, attr in PROVISIONED)
        fixed = [
            name
            for (name, _), was, now in zip(
                PROVISIONED, before, after, strict=True
            )
            # ⚠️ `now != was`, NOT `not was`. A flow whose id was REPLACED —
            # the version-bump path — went from one object to another, and
            # reporting "repaired nothing" about it is how an operator concludes
            # the bump did not take.
            if now and now != was
        ]
        if fixed:
            log.info(
                "restaurant %s: repaired %s flow(s)",
                account.restaurant_id, ", ".join(fixed),
            )
        return fixed

    async def _autopublish(
        self,
        account,
        meta,
        token: str,
        attr: str,
        flow_id: str | None,
        *,
        first_attempt: bool = True,
    ) -> None:
        """Publish a flow we just provisioned, if it validated clean (§229).

        ⚠️ **THIS IS THE STEP THAT MADE "ONBOARDED" MEAN "WORKING".** Every
        `_provision_*` creates a DRAFT and nothing published it, so a restaurant
        went live with seven objects that render only to a number holding a role
        on the Meta app — and the only mechanism was an engineer noticing and
        running `flows publish`. §196's sentence about a capability column
        applies to a capability STEP just as well.

        ⚠️ **FAILING IS SAFE, WHICH IS THE WHOLE LICENCE FOR DOING THIS
        AUTOMATICALLY.** Publishing needs a verified business and healthy
        messaging quality that this code cannot assert, so Meta will sometimes
        refuse. A refusal leaves the flow a DRAFT, and since §228 a DRAFT is
        DECLINED rather than sent: the diner gets the conversational path
        instead of a card that does nothing. The worst case is the behaviour
        that existed before this method.

        ⚠️ **AND IT NEVER PUBLISHES SOMETHING IT DID NOT JUST VALIDATE.** Each
        caller reaches this only after reading `validation_errors` back and
        finding none — Meta answers 200 and puts a broken layout in the body, so
        that read is what stands between this and publishing a form that cannot
        render. A flow we ADOPTED (§223) is already published and never arrives
        here, because the status recorded for it says so.

        Raises nothing: a tenant whose flow cannot be published must still
        finish onboarding.
        """
        from app.chat.flow_publish import PUBLISHED, record_flow_status

        if not settings.flows_autopublish or not flow_id:
            return
        if (account.flow_status or {}).get(attr) == PUBLISHED:
            return
        # ⚠️ **THE FIRST REFUSAL ON AN ENDPOINT-BACKED FLOW IS EXPECTED, AND
        # LOGGING IT AT ERROR MADE EVERY ONBOARDING CRY WOLF (§234).** Meta
        # health-checks a data-exchange endpoint asynchronously and will not
        # publish until it has, so a flow created seconds ago is refused as a
        # matter of course — measured on restaurant 17, where the same three
        # published on a retry fifteen minutes later with no code change. A
        # static flow has no endpoint to check and publishes first time.
        #
        # So three ERRORs on every onboarding, all of them expected, which is
        # exactly how a real refusal becomes invisible. The periodic sweep
        # publishes them on the next tick; this says so at INFO instead, and
        # keeps ERROR for a flow that has no excuse — one with no endpoint, or
        # one still refused after the sweep has had its turn.
        expected = first_attempt and attr in self.ENDPOINT_BACKED
        try:
            # ⚠️ **A FALSY RETURN IS A REFUSAL TOO, AND DROPPING THAT CHECK MADE
            # THIS REPORT SUCCESS ON FAILURE.** `publish_flow` raises with
            # Meta's words now (§234) and is still typed `-> bool`, so a caller
            # that only catches exceptions treats `False` as published. Both
            # shapes mean the same thing and both have to land in the same
            # place; the test with a fake that returns False is what caught it.
            if not await meta.publish_flow(flow_id, token):
                raise OnboardingError(
                    f"Meta did not publish flow {flow_id} and gave no reason",
                    permanent=False,
                )
        except Exception as exc:  # noqa: BLE001 — never fails an onboarding
            if expected:
                log.info(
                    "restaurant %s: %s %s not published yet (%s) — Meta "
                    "health-checks the endpoint first; the next tick retries",
                    account.restaurant_id, attr, flow_id, exc,
                )
            else:
                log.error(
                    "restaurant %s: %s %s could not be published (%s) — it "
                    "stays a DRAFT, so the send path declines it (§228) and the "
                    "ladder runs. Meta's own words are above.",
                    account.restaurant_id, attr, flow_id, exc,
                )
            return
        record_flow_status(account, attr, PUBLISHED)
        log.info(
            "restaurant %s: %s %s published",
            account.restaurant_id, attr, flow_id,
        )

    async def _provision_order_flow(self, account, meta, token: str) -> None:
        """Give this WABA NOKVO's order flow. Never fails an onboarding.

        REPORTED, NOT RAISED, the same way `identity/owner.py` treats the
        owner's console account. A restaurant with no flow is a restaurant whose
        diners get the reply-button cart — worse, and working. Throwing here
        would discard a verified WhatsApp connection and a spent, single-use
        signup code over a form layout.

        The flow id is what `CartFlow.offer` checks before it will send a flow
        at all, so a null here is the honest representation of "no flow" rather
        than something that has to be remembered elsewhere.
        """
        from app.chat import flow as flowmod

        # ⚠️ **GUARDED SINCE §226, BECAUSE THIS NOW RUNS ON EVERY TICK.** It had
        # no guard while `repair_flows` only reached it for a NULL column; it is
        # in the unconditional pass now, so without this a healthy flow would be
        # re-adopted hourly and log a WARNING each time — noise that makes a real
        # adoption unfindable, which is the failure `_repair_blocked` exists to
        # avoid. `_flow_named` compares the JSON as well as the name, so falling
        # through means the published object genuinely is not what we build.
        if account.cart_flow_id and await _flow_named(
            account, ORDER_FLOW_NAME, account.cart_flow_id, flowmod.flow_json(),
            attr="cart_flow_id",
        ):
            return
        if account.cart_flow_id:
            log.info(
                "restaurant %s: order flow %s is not '%s' any more; "
                "re-provisioning",
                account.restaurant_id, account.cart_flow_id, ORDER_FLOW_NAME,
            )
            account.cart_flow_id = None
            forget_flow_status(account, "cart_flow_id")

        try:
            result = await meta.ensure_order_flow(
                account.waba_id, token, ORDER_FLOW_NAME, flowmod.flow_json()
            )
        except Exception as exc:  # noqa: BLE001 — never fails an onboarding
            log.warning(
                "restaurant %s: order flow not provisioned (%s)",
                account.restaurant_id, exc,
            )
            return

        # READ THE WRITE BACK. Meta answers 200 and puts the problem in the
        # body, so a broken layout is a success response and a flow that never
        # renders.
        errors = result.get("validation_errors") or []
        if errors:
            log.error(
                "restaurant %s: order flow %s has %d validation error(s): %s",
                account.restaurant_id, result.get("id"), len(errors), errors[:2],
            )
            return

        account.cart_flow_id = result.get("id") or None
        record_flow_status(account, "cart_flow_id", result.get("status"))
        await self._autopublish(
            account, meta, token, "cart_flow_id", account.cart_flow_id
        )
        log.info(
            "restaurant %s: order flow %s ready",
            account.restaurant_id, account.cart_flow_id,
        )

    async def _provision_customize_flow(self, account, meta, token: str) -> None:
        """The customization flow. Same contract as the order flow above.

        SEPARATE AND INDEPENDENTLY FALLIBLE. A tenant may end up with one flow
        and not the other, and both nulls are honest: `CartFlow.offer` falls
        back to the button cart and `CustomizeFlow.offer` falls back to the
        button picker. Neither absence stops anyone ordering.
        """
        from app.chat import customize as customizemod

        if account.customize_flow_id and await _flow_named(
            account, CUSTOMIZE_FLOW_NAME, account.customize_flow_id,
            customizemod.flow_json(), attr="customize_flow_id",
        ):
            return
        if account.customize_flow_id:
            log.info(
                "restaurant %s: customize flow %s is not '%s' any more; "
                "re-provisioning",
                account.restaurant_id, account.customize_flow_id,
                CUSTOMIZE_FLOW_NAME,
            )
            account.customize_flow_id = None
            forget_flow_status(account, "customize_flow_id")

        try:
            result = await meta.ensure_order_flow(
                account.waba_id,
                token,
                CUSTOMIZE_FLOW_NAME,
                customizemod.flow_json(),
            )
        except Exception as exc:  # noqa: BLE001 — never fails an onboarding
            log.warning(
                "restaurant %s: customize flow not provisioned (%s)",
                account.restaurant_id, exc,
            )
            return

        errors = result.get("validation_errors") or []
        if errors:
            log.error(
                "restaurant %s: customize flow %s has %d validation error(s): %s",
                account.restaurant_id, result.get("id"), len(errors), errors[:2],
            )
            return

        account.customize_flow_id = result.get("id") or None
        record_flow_status(account, "customize_flow_id", result.get("status"))
        await self._autopublish(
            account, meta, token, "customize_flow_id", account.customize_flow_id
        )
        log.info(
            "restaurant %s: customize flow %s ready",
            account.restaurant_id, account.customize_flow_id,
        )


    async def _repair_endpoint_only(self, account) -> None:
        """The endpoint check for an account with nothing else to fix."""
        from app.core import crypto

        try:
            token = crypto.decrypt_json(account.credentials_encrypted).get(
                "access_token"
            )
        except Exception:  # noqa: BLE001
            return
        if not (token and account.waba_id):
            return
        await self._repair_flow_endpoints(account, self._meta(), token)
        # ⚠️ AND THE CHECKOUT FLOW, for the same reason the endpoint is checked
        # here: a STALE one is invisible to the `missing` list by construction,
        # because the id is set. That is exactly the §68 shape this method's
        # own docstring warns about, and it bit again — a version bump left
        # every tenant pinned to the previous, broken flow object with the
        # repair reporting "nothing missing".
        await self._provision_order_flow_v3(account, self._meta(), token)

    #: The flows that carry a data-exchange endpoint, and therefore the ones
    #: whose `endpoint_uri` can go stale.
    #:
    #: ⚠️ **THREE, AND ONLY ONE OF THEM WAS EVER REPAIRED (§230).** The tracker
    #: was the first endpoint-backed flow and this repair was written for it by
    #: name. v3 and the dine-in form came later, both pass `endpoint_uri`, and
    #: both were silently left out — so a flow that outlived an endpoint-token
    #: change kept calling a dead URL forever. Measured on restaurant 15: v2 and
    #: v3 pointed at `…/flows/xF4rfq…` while the account's own token was
    #: `…/flows/Oy6nig…`.
    ENDPOINT_BACKED = (
        "tracking_flow_id",
        "cart_flow_v3_id",
        "cart_flow_v2_id",
        "table_flow_id",
    )

    async def _repair_flow_endpoints(self, account, meta, token: str) -> None:
        """Point every endpoint-backed flow at this tenant's own endpoint.

        ⚠️ **IT WAS `_repair_tracking_endpoint` AND IT COVERED ONE FLOW OF FOUR
        (§230).** `ensure_order_flow` passes `endpoint_uri` only when it
        CREATES, so an existing flow's endpoint is frozen at whatever it was
        born with — and the repair for that was written for the tracker, by
        name, before three more endpoint-backed flows existed.
        """
        for attr in self.ENDPOINT_BACKED:
            await self._repair_one_endpoint(account, meta, token, attr)

    async def _repair_one_endpoint(
        self, account, meta, token: str, attr: str
    ) -> None:
        """Point ONE existing flow at this tenant's own endpoint.

        ⚠️ THE CASE `repair_flows` STRUCTURALLY COULD NOT SEE. It provisions
        what is MISSING, and a tracker whose id is set is not missing — so a
        flow registered against a stale URL stayed registered against it
        forever. Two of those have now happened to the same flow: a dead ngrok
        tunnel, and then the shared `DELIVERY_CALLBACK_TOKEN` path that stopped
        resolving when endpoints became per tenant.

        Reads Meta's registered value rather than assuming; a no-op when it
        already matches, so this is safe on every tick.
        """
        flow_id = getattr(account, attr, None)
        want = _tracking_endpoint(account)
        if not (flow_id and want):
            return
        try:
            status, have = await meta.flow_state_of(flow_id, token)
        except Exception as exc:  # noqa: BLE001 — a probe must not fail a repair
            log.warning(
                "restaurant %s: could not read %s's endpoint (%s)",
                account.restaurant_id, attr, exc,
            )
            return
        if have == want:
            return
        # ⚠️ **NEVER ON A PUBLISHED FLOW, AND THIS COST A LIVE TRACKER (§224).**
        # Repointing is an EDIT, and Meta's answer to an edit is to return the
        # Flow to DRAFT — which renders to nobody but role-holders.
        # `meta.set_flow_endpoint`'s own docstring already said "Safe on a
        # DRAFT"; this function never asked, because while it existed a tracker
        # with a stale endpoint always had an id given to it at CREATE time, so
        # the published case could not arise.
        #
        # §223 made it arise. Adopting a published-and-untracked flow fills the
        # column, this then ran against a PUBLISHED object, and restaurant 15's
        # `NOKVO Dine tracking` went PUBLISHED → DRAFT on 2026-10-11 at 09:14Z.
        # Measured, not theorised: the next `diagnose flow-published` printed
        # "⚠️ will not open for a diner" against it.
        #
        # ⚠️ **AND REFUSING IS NOT "LEAVING IT BROKEN", IT IS LEAVING IT NO MORE
        # BROKEN.** A published tracker on a dead endpoint opens to an error; a
        # DRAFT one cannot be opened at all AND needs a deliberate republish to
        # undo, with Meta keeping only the last five versions. A reconciler must
        # not take a live object out of service in order to improve it — that is
        # `flows publish`'s job, behind the workflow gated on typing PUBLISH.
        # ERROR, not WARNING, because somebody has to act on it.
        if status == "PUBLISHED":
            log.error(
                "restaurant %s: %s %s is PUBLISHED and points at %s, not this "
                "tenant's own — NOT repointed, because an edit would return it "
                "to DRAFT and stop it reaching diners. The remedy is a NEW "
                "object: bump its NAME and let the reconciler mint one, which "
                "is created with the right endpoint and published by §229.",
                account.restaurant_id, attr, flow_id, have,
            )
            return
        try:
            await meta.set_flow_endpoint(flow_id, token, want)
        except Exception as exc:  # noqa: BLE001
            log.warning(
                "restaurant %s: %s endpoint not repointed (%s)",
                account.restaurant_id, attr, exc,
            )
            return
        log.warning(
            "restaurant %s: %s endpoint repointed from %s to this tenant's own",
            account.restaurant_id, attr, have,
        )

    async def _provision_flow_key(self, account, meta, token: str) -> None:
        """Give this NUMBER a Flow keypair, and Meta the public half.

        ⚠️ MUST RUN BEFORE `_provision_tracking_flow`. Meta encrypts with
        whatever key the number holds at the moment a diner opens the flow, so
        registering the flow first leaves a window where it exists and cannot
        be read. Cheap to get right, invisible to get wrong.

        ⚠️ THE PRIVATE HALF GOES IN `credentials_encrypted`, the Fernet bundle
        that already holds the access token — the column's own docstring
        invites it ("one opaque column rather than one per secret"). The cost
        is honest and worth stating: `whatsapp_credentials_key` rotation now
        takes the flow endpoint down with it, because an unreadable bundle is
        an undecryptable flow.

        Idempotent: returns immediately when the account already has a key AND
        Meta agrees the signature is valid.
        """
        from app.chat import flow_crypto
        from app.core import crypto

        if not account.phone_number_id:
            return

        try:
            bundle = crypto.decrypt_json(account.credentials_encrypted)
        except Exception:  # noqa: BLE001
            _repair_blocked("credentials_unreadable", account.restaurant_id)
            return

        if bundle.get("flow_private_key"):
            # ⚠️ THE READ-BACK, NOT THE COLUMN. A stored key proves we generated
            # one; only Meta can say whether the number still holds the matching
            # public half — and it does NOT, after a number is re-registered.
            # That is the state that produced `MISMATCH` in production.
            try:
                held = await meta.business_encryption(account.phone_number_id, token)
            except Exception:  # noqa: BLE001 — a probe must not fail onboarding
                held = {}
            if (held.get("business_public_key_signature_status") or "") == "VALID":
                return

        private, public = flow_crypto.generate_keys()
        try:
            await meta.set_business_encryption(
                account.phone_number_id, token, public
            )
        except Exception as exc:  # noqa: BLE001 — never fails an onboarding
            log.warning(
                "restaurant %s: flow public key not uploaded (%s)",
                account.restaurant_id, exc,
            )
            return

        # ⚠️ STORED ONLY AFTER META ACCEPTED IT. Storing first and uploading
        # second would leave a private key with no counterpart registered
        # anywhere — indistinguishable from a working account until a diner
        # opens the tracker.
        bundle["flow_private_key"] = private
        account.credentials_encrypted = crypto.encrypt_json(bundle)
        account.flow_key_uploaded_at = _now()
        log.info(
            "restaurant %s: flow key registered on %s",
            account.restaurant_id, account.phone_number_id,
        )

    async def _provision_table_flow(self, account, meta, token: str) -> None:
        """The dine-in order form (§191). Same contract as its siblings.

        ⚠️ CREATED AS A DRAFT AND NEVER PUBLISHED HERE, like every other flow.
        A null `table_flow_id` means a table scan falls back to the ordinary
        greeting and the chat path — which is exactly what §190 shipped, so the
        fallback is a tested surface rather than a theoretical one.

        ⚠️ **AND THE VALIDATION ERRORS ARE THE POINT OF READING THE WRITE BACK
        HERE.** This is the first flow in the product to put an IMAGE inside a
        list component, and the first to bind a `CheckboxGroup` to a dynamic
        `data-source`. Meta answers 200 and puts the refusal in the body, so
        without this the first sign of a bad menu screen would be a diner
        staring at a form that will not open.
        """
        from app.chat import table_flow

        if account.table_flow_id and await _flow_named(
            account, table_flow.NAME, account.table_flow_id,
            table_flow.flow_json(), attr="table_flow_id",
        ):
            return
        if account.table_flow_id:
            log.info(
                "restaurant %s: table flow %s is not '%s'; re-provisioning",
                account.restaurant_id, account.table_flow_id, table_flow.NAME,
            )
            account.table_flow_id = None
            forget_flow_status(account, "table_flow_id")
        endpoint = _tracking_endpoint(account)
        if endpoint is None:
            log.info(
                "restaurant %s: table flow skipped — no endpoint configured",
                account.restaurant_id,
            )
            return

        try:
            result = await meta.ensure_order_flow(
                account.waba_id, token, table_flow.NAME, table_flow.flow_json(),
                endpoint_uri=endpoint,
            )
        except Exception as exc:  # noqa: BLE001 — never fails an onboarding
            log.warning(
                "restaurant %s: table flow not provisioned (%s)",
                account.restaurant_id, exc,
            )
            return

        errors = result.get("validation_errors") or []
        if errors:
            log.error(
                "restaurant %s: table flow %s has %d validation error(s): %s",
                account.restaurant_id, result.get("id"), len(errors), errors[:2],
            )
            return

        account.table_flow_id = result.get("id") or None
        record_flow_status(account, "table_flow_id", result.get("status"))
        await self._autopublish(
            account, meta, token, "table_flow_id", account.table_flow_id
        )

    async def _provision_order_flow_v3(self, account, meta, token: str) -> None:
        """The consolidated checkout flow. Same contract as its siblings.

        ⚠️ CREATED AS A DRAFT AND NEVER PUBLISHED HERE. Doubly so for this one:
        it is four screens rather than two, so there is four times as much to
        get wrong and exactly as little opportunity to fix it afterwards. A
        null `cart_flow_v3_id` falls back to v2, then to the static flow, then
        to buttons — every rung works without the one above.
        """
        from app.chat import order_flow_v3 as v3

        if account.cart_flow_v3_id and await _flow_named(
            account, v3.NAME, account.cart_flow_v3_id, v3.flow_json(),
            attr="cart_flow_v3_id",
        ):
            return
        if account.cart_flow_v3_id:
            # ⚠️ THE STORED ID IS A DIFFERENT FLOW NOW, so it is not ours to
            # keep. A published flow cannot be corrected, only replaced, and a
            # replacement is a NEW object with a new id — so a version bump
            # looks exactly like this: an id that points at a flow carrying the
            # previous name. Clearing it lets `ensure_order_flow` mint the
            # current one, which is the §68 lesson in its most literal form —
            # a stored id is not a usable flow.
            log.info(
                "restaurant %s: checkout flow %s is not '%s'; re-provisioning",
                account.restaurant_id, account.cart_flow_v3_id, v3.NAME,
            )
            account.cart_flow_v3_id = None
            forget_flow_status(account, "cart_flow_v3_id")
        endpoint = _tracking_endpoint(account)
        if endpoint is None:
            log.info(
                "restaurant %s: checkout v3 skipped — no endpoint configured",
                account.restaurant_id,
            )
            return

        try:
            result = await meta.ensure_order_flow(
                account.waba_id, token, v3.NAME, v3.flow_json(),
                endpoint_uri=endpoint,
            )
        except Exception as exc:  # noqa: BLE001 — never fails an onboarding
            log.warning(
                "restaurant %s: checkout v3 not provisioned (%s)",
                account.restaurant_id, exc,
            )
            return

        # READ THE WRITE BACK — Meta answers 200 and puts the problem in the
        # body. On a four-screen flow this is the only thing standing between a
        # typo and a permanently broken checkout.
        errors = result.get("validation_errors") or []
        if errors:
            log.error(
                "restaurant %s: checkout v3 %s has %d validation error(s): %s",
                account.restaurant_id, result.get("id"), len(errors), errors[:2],
            )
            return

        account.cart_flow_v3_id = result.get("id") or None
        record_flow_status(account, "cart_flow_v3_id", result.get("status"))
        await self._autopublish(
            account, meta, token, "cart_flow_v3_id", account.cart_flow_v3_id
        )

    async def _provision_menu_flow(self, account, meta, token: str) -> None:
        """The paged quantity form `menu_picker` sends. Same contract as above.

        ⚠️ **THIS DID NOT EXIST UNTIL §231, AND THE RUNG HAD NEVER WORKED.**
        `menu_picker.offer` returns None when `account.menu_flow_id` is falsy,
        and nothing in this file ever set it — `activate()` called six
        provisioners and `repair_flows` knew six names. So the column was NULL
        on every tenant that has ever existed, `NOKVO Dine add items v1` was on
        no WABA, and the middle rung of the menu ladder returned None every
        time it was reached. v3, then nothing, then a plain category list.
        §68's shape once more, with a twist: the id was not merely unset, the
        CODE TO SET IT was absent, so no repair could find it.
        """
        from app.chat import menu_picker

        if account.menu_flow_id and await _flow_named(
            account, menu_picker.NAME, account.menu_flow_id,
            menu_picker.flow_json(), attr="menu_flow_id",
        ):
            return
        if account.menu_flow_id:
            log.info(
                "restaurant %s: menu flow %s is not '%s' any more; "
                "re-provisioning",
                account.restaurant_id, account.menu_flow_id, menu_picker.NAME,
            )
            account.menu_flow_id = None
            forget_flow_status(account, "menu_flow_id")

        try:
            # ⚠️ NO `endpoint_uri`. It is a STATIC flow — `terminal: true`, a
            # `complete` footer, every label baked into the send payload — so
            # it needs no endpoint and no encryption key, which is exactly why
            # it is a useful rung beneath the ones that do.
            result = await meta.ensure_order_flow(
                account.waba_id, token, menu_picker.NAME, menu_picker.flow_json()
            )
        except Exception as exc:  # noqa: BLE001 — never fails an onboarding
            log.warning(
                "restaurant %s: menu flow not provisioned (%s)",
                account.restaurant_id, exc,
            )
            return

        errors = result.get("validation_errors") or []
        if errors:
            log.error(
                "restaurant %s: menu flow %s has %d validation error(s): %s",
                account.restaurant_id, result.get("id"), len(errors), errors[:2],
            )
            return

        account.menu_flow_id = result.get("id") or None
        record_flow_status(account, "menu_flow_id", result.get("status"))
        await self._autopublish(
            account, meta, token, "menu_flow_id", account.menu_flow_id
        )

    async def _provision_order_flow_v2(self, account, meta, token: str) -> None:
        """The endpoint-backed checkout flow. Same contract as its siblings.

        ⚠️ CREATED AS A DRAFT AND NEVER PUBLISHED HERE, like every other flow —
        `ensure_order_flow` does not publish and `publish_flow` has one caller,
        the operator CLI. That matters more for this one than for any of them:
        it is the surface a restaurant cannot trade without, and a published
        flow can never be updated.

        A null `cart_flow_v2_id` means checkout falls back to the published
        static flow, which is the state every tenant is in until somebody
        deliberately publishes this. Nothing here may fail an onboarding.
        """
        from app.chat import order_flow_v2 as v2

        # ⚠️ **THIS GUARD USED TO BE A BARE `if id: return`, AND v3's WAS NOT.**
        # The asymmetry meant a version bump re-minted v3 and silently skipped
        # v2 forever: a published flow cannot be updated, so the ONLY way to
        # change its JSON is a new object under a new name, and the stored id
        # pointing at the old name is the signal. Without this branch, v2 was
        # frozen at whatever JSON it was first created with — which is how the
        # consent ticks in §143 could have been merged, deployed and still never
        # reached a diner.
        if account.cart_flow_v2_id and await _flow_named(
            account, v2.NAME, account.cart_flow_v2_id, v2.flow_json(),
            attr="cart_flow_v2_id",
        ):
            return
        if account.cart_flow_v2_id:
            log.info(
                "restaurant %s: checkout v2 %s is not '%s'; re-provisioning",
                account.restaurant_id, account.cart_flow_v2_id, v2.NAME,
            )
            account.cart_flow_v2_id = None
            forget_flow_status(account, "cart_flow_v2_id")
        endpoint = _tracking_endpoint(account)
        if endpoint is None:
            # Same precondition as the tracker: a data-exchange flow without a
            # registered endpoint opens to an error on somebody's phone.
            log.info(
                "restaurant %s: checkout v2 skipped — no endpoint configured",
                account.restaurant_id,
            )
            return

        try:
            result = await meta.ensure_order_flow(
                account.waba_id, token, v2.NAME, v2.flow_json(),
                endpoint_uri=endpoint,
            )
        except Exception as exc:  # noqa: BLE001 — never fails an onboarding
            log.warning(
                "restaurant %s: checkout v2 not provisioned (%s)",
                account.restaurant_id, exc,
            )
            return

        # READ THE WRITE BACK. Meta answers 200 and puts the problem in the
        # body, so a broken layout is a success response and a flow that never
        # renders — and this one can never be edited after publishing.
        errors = result.get("validation_errors") or []
        if errors:
            log.error(
                "restaurant %s: checkout v2 %s has %d validation error(s): %s",
                account.restaurant_id, result.get("id"), len(errors), errors[:2],
            )
            return

        account.cart_flow_v2_id = result.get("id") or None
        record_flow_status(account, "cart_flow_v2_id", result.get("status"))
        await self._autopublish(
            account, meta, token, "cart_flow_v2_id", account.cart_flow_v2_id
        )
        log.info(
            "restaurant %s: checkout v2 %s ready (DRAFT)",
            account.restaurant_id, account.cart_flow_v2_id,
        )

    async def _provision_tracking_flow(self, account, meta, token: str) -> None:
        """The diner's order tracker. Same contract as the two above.

        SEPARATE AND INDEPENDENTLY FALLIBLE, like its siblings. A null
        `tracking_flow_id` means the diner is simply not sent a tracker — the
        order, the notifications and the rider all work exactly as they did
        before this flow existed. Nothing here may fail an onboarding.
        """
        from app.chat import tracking_flow as trackingmod

        # ⚠️ **GUARDED SINCE §229, BECAUSE THIS NOW RUNS ON EVERY TICK.** It had
        # no guard while `repair_flows` reached it only for a NULL column; it is
        # in the unconditional pass now — that is what finally makes a demoted
        # tracker visible — so without this a healthy one would be re-uploaded
        # hourly. `_flow_named` records the status while it is there, which is
        # the whole reason the tracker needed to be in the pass at all.
        if account.tracking_flow_id and await _flow_named(
            account, TRACKING_FLOW_NAME, account.tracking_flow_id,
            trackingmod.flow_json(), attr="tracking_flow_id",
        ):
            return
        if account.tracking_flow_id:
            log.info(
                "restaurant %s: tracker %s is not '%s' any more, or its JSON "
                "has moved on; re-provisioning",
                account.restaurant_id, account.tracking_flow_id,
                TRACKING_FLOW_NAME,
            )
            account.tracking_flow_id = None
            forget_flow_status(account, "tracking_flow_id")

        if _tracking_endpoint(account) is None:
            log.warning(
                "restaurant %s: tracking flow skipped — PUBLIC_BASE_URL or "
                "DELIVERY_CALLBACK_TOKEN is unset, and a data-exchange flow "
                "without a reachable endpoint opens to an error",
                account.restaurant_id,
            )
            return

        try:
            result = await meta.ensure_order_flow(
                account.waba_id,
                token,
                TRACKING_FLOW_NAME,
                trackingmod.flow_json(),
                # ⚠️ THE ONLY FLOW HERE WITH AN ENDPOINT, and it does not work
                # without one: Meta validates `data_api_version` against a
                # registered URI and refuses the JSON otherwise. Unset
                # `PUBLIC_BASE_URL` or `DELIVERY_CALLBACK_TOKEN` therefore fails
                # provisioning loudly rather than creating a flow that opens to
                # an error on somebody's phone.
                endpoint_uri=_tracking_endpoint(account),
            )
        except Exception as exc:  # noqa: BLE001 — never fails an onboarding
            log.warning(
                "restaurant %s: tracking flow not provisioned (%s)",
                account.restaurant_id, exc,
            )
            return

        # READ THE WRITE BACK. Meta answers 200 and puts the problem in the
        # body, so a broken layout is a success response and a flow that never
        # renders.
        errors = result.get("validation_errors") or []
        if errors:
            log.error(
                "restaurant %s: tracking flow %s has %d validation error(s): %s",
                account.restaurant_id, result.get("id"), len(errors), errors[:2],
            )
            return

        account.tracking_flow_id = result.get("id") or None
        record_flow_status(account, "tracking_flow_id", result.get("status"))
        await self._autopublish(
            account, meta, token, "tracking_flow_id", account.tracking_flow_id
        )
        log.info(
            "restaurant %s: tracking flow %s ready",
            account.restaurant_id, account.tracking_flow_id,
        )

    # ------------------------------------------------------------------- poll
    async def poll(self, account: WhatsAppAccount, *, actor: str) -> WhatsAppAccount:
        """Ask the provider where onboarding got to, and promote if it is done.

        This is how an account reaches `live`. Gupshup documents no completion
        webhook, so nothing else can move it.
        """
        # THE GUARD WAS PROVIDER-SHAPED AND ONLY ONE PROVIDER FIT IT.
        #
        # It read `if not account.provider_app_id` — Gupshup's per-tenant app
        # id, which a Meta account never has. So every Meta account returned
        # here untouched and was never polled: stuck below `live` forever with
        # nothing anywhere reporting a problem, which is README §2's shape
        # exactly. Each provider is now asked for the identifier it actually
        # uses.
        if account.provider is ChannelProvider.meta_cloud:
            if not account.waba_id:
                return account
            return await self._poll_meta(account, actor=actor)

        provider = self._provider(account)
        if not account.provider_app_id:
            return account

        account.polled_at = _now()
        try:
            state = await provider.poll_status(account.provider_app_id)
        except OnboardingError as exc:
            account.last_error = str(exc)[:500]
            await self._db.commit()
            log.warning("poll failed for restaurant %s: %s", account.restaurant_id, exc)
            return account

        previous_phone_id = account.phone_number_id
        self._apply(account, state)
        account.last_provider_state = state.raw or None
        account.last_error = None

        # HEALTH IS CHECKED BEFORE COMPLETENESS, and the order matters. An
        # unhealthy account still reports full identity, so testing
        # completeness first sends a suspended restaurant down the
        # still-onboarding branch and it is never suspended at all.
        if not state.healthy and account.status is ConnectionStatus.live:
            await self._transition(
                account,
                ConnectionStatus.suspended,
                actor=actor,
                detail={"reason": "provider reports the account is not healthy"},
            )
            await self._commit(previous_phone_id, account)
            return account

        if not state.complete or not state.healthy:
            if account.status is ConnectionStatus.link_sent:
                await self._transition(
                    account, ConnectionStatus.awaiting_meta, actor=actor
                )
            await self._commit(previous_phone_id, account)
            return account

        if account.status is ConnectionStatus.live:
            await self._commit(previous_phone_id, account)
            return account

        # THE PROMOTION. Identity is not enough — the subscription has to read
        # back as ours, or this account goes live and silently drops every
        # inbound message.
        try:
            verified = await provider.ensure_subscription(account.provider_app_id)
        except OnboardingError as exc:
            account.last_error = str(exc)[:500]
            await self._commit(previous_phone_id, account)
            return account

        if not verified:
            account.last_error = (
                "provider identity is ready but our inbound subscription does "
                "not read back as ours — not promoting to live"
            )
            log.error(
                "restaurant %s: refusing to promote, subscription unverified",
                account.restaurant_id,
            )
            await self._commit(previous_phone_id, account)
            return account

        account.subscription_verified_at = _now()
        account.went_live_at = _now()
        await self._transition(
            account,
            ConnectionStatus.live,
            actor=actor,
            detail={
                "waba_id": account.waba_id,
                "phone_number_id": account.phone_number_id,
                "portable": account.is_portable,
            },
        )
        log.info(
            "restaurant %s is live on %s (%s)",
            account.restaurant_id, account.provider.value, account.display_phone_number,
        )
        await self._commit(previous_phone_id, account)
        return account

    @staticmethod
    def _apply(account: WhatsAppAccount, state: ProviderState) -> None:
        """Copy what the provider knows onto the row, without erasing what we have.

        Only overwrites with a truthy value. A poll that comes back sparse —
        which happens mid-onboarding — must not blank a `waba_id` that a
        previous poll established.
        """
        for column, value in (
            ("waba_id", state.waba_id),
            ("phone_number_id", state.phone_number_id),
            ("display_phone_number", state.display_phone_number),
            ("verified_name", state.verified_name),
            ("meta_business_id", state.meta_business_id),
            ("quality_rating", state.quality_rating),
            ("platform_type", state.platform_type),
            ("messaging_limit", state.messaging_limit),
        ):
            if value:
                setattr(account, column, value)

    @staticmethod
    def to_wa_me(display_phone_number: str | None) -> str | None:
        """Meta's pretty number as `restaurants.whatsapp_phone` wants it.

        `+1 555-484-4639` -> `15554844639`. The column's contract is E.164
        DIGITS WITH NO '+', because discovery builds `wa.me/<number>` straight
        from it and a '+' produces a link that looks right and opens nothing —
        `schemas/admin.py` refuses one on the way in for the same reason.

        Returns None for anything outside 8-15 digits rather than storing it.
        Meta's test numbers and every real E.164 number sit inside that range,
        so a value outside it is a parse that went wrong, and a wrong handoff
        link is worse than no link: discovery falls back cleanly on null and
        cannot fall back from a number that simply does not answer.
        """
        if not display_phone_number:
            return None
        digits = "".join(c for c in display_phone_number if c.isdigit())
        return digits if 8 <= len(digits) <= 15 else None

    async def _mirror_number(self, account: WhatsAppAccount) -> None:
        """Keep `restaurants.whatsapp_phone` in step with the connected number.

        WITHOUT THIS A LIVE RESTAURANT IS INVISIBLE TO DISCOVERY. `activate()`
        learns the number from Meta and stores it on `whatsapp_accounts`, and
        that is the row nothing else reads: `app/api/discovery.py` builds the
        diner handoff from `restaurants.whatsapp_phone` in five places. Every
        restaurant onboarded through Embedded Signup reached `live` with that
        column still NULL — connected, taking messages, and impossible for a
        diner to be handed off to. Found on 2026-08-27 on the first real
        onboarding, not in a test.

        THE PROVIDER WINS over a value somebody typed. The WABA's number is the
        one that actually receives messages, so a staff-entered number that
        disagrees is not a preference — it is a `wa.me` link to a phone the bot
        does not answer on. The overwrite is logged, because silently changing
        a field a human set is the kind of thing that should leave a trace.

        Called from `_commit`, which every path that can change the number goes
        through — `activate`, `poll`, `_poll_meta` — so a fifth path added later
        inherits this rather than having to remember it.
        """
        number = self.to_wa_me(account.display_phone_number)
        if not number:
            return

        restaurant = await self._db.get(Restaurant, account.restaurant_id)
        if restaurant is None or restaurant.whatsapp_phone == number:
            return

        if restaurant.whatsapp_phone:
            log.warning(
                "restaurant %s: replacing whatsapp_phone %s with the connected "
                "number %s",
                restaurant.id, restaurant.whatsapp_phone, number,
            )
        restaurant.whatsapp_phone = number

    async def _commit(self, previous_phone_id: str | None, account: WhatsAppAccount):
        await self._mirror_number(account)
        await self._db.commit()
        # The number can APPEAR for the first time on this poll, so the cache
        # has to be cleared for both the old key and the new one. Missing this
        # means a freshly-live restaurant's first messages resolve to nothing
        # for a minute — which looks exactly like the bot being broken.
        routing.invalidate(previous_phone_id)
        routing.invalidate(account.phone_number_id)
        registry.invalidate(account.restaurant_id)

    async def _poll_meta(self, account: WhatsAppAccount, *, actor: str):
        """Health and identity for a Meta account.

        `activate()` is what promotes a NEW connection; this keeps an existing
        one honest — it demotes a live account Meta has stopped, and finishes
        one that stalled between subscribe and promote.

        Errors are recorded rather than raised: the reconciler drives this on a
        timer, and a Graph blip must not park a restaurant.
        """
        meta = self._meta()
        creds = crypto.decrypt_json(account.credentials_encrypted)
        token = creds.get("access_token") or ""
        if not token:
            return account

        account.polled_at = _now()
        try:
            state = await meta.poll_status(account.waba_id, token)
        except OnboardingError as exc:
            account.last_error = str(exc)[:500]
            await self._db.commit()
            log.warning("poll failed for restaurant %s: %s", account.restaurant_id, exc)
            return account

        previous_phone_id = account.phone_number_id
        self._apply(account, state)
        account.last_provider_state = state.raw or None

        # HEALTH BEFORE COMPLETENESS, for the reason the Gupshup path records:
        # an unhealthy account still reports full identity, so testing
        # completeness first sends a suspended restaurant down the
        # still-onboarding branch and it is never suspended at all.
        if not state.healthy and account.status is ConnectionStatus.live:
            await self._transition(
                account,
                ConnectionStatus.suspended,
                actor=actor,
                detail={"reason": "Meta reports the account is not healthy"},
            )
            await self._commit(previous_phone_id, account)
            return account

        if account.status is ConnectionStatus.live or not state.complete:
            await self._commit(previous_phone_id, account)
            return account

        # Stalled below live. Re-verify the subscription rather than assume it,
        # then promote — the same rule `activate()` applies.
        try:
            verified = await meta.ensure_subscription(account.waba_id, token)
        except OnboardingError as exc:
            account.last_error = str(exc)[:500]
            await self._commit(previous_phone_id, account)
            return account

        if not verified:
            account.last_error = (
                "identity is ready but our inbound subscription does not read "
                "back as ours — not promoting to live"
            )
            await self._commit(previous_phone_id, account)
            return account

        account.last_error = None
        account.subscription_verified_at = _now()
        account.went_live_at = _now()
        await self._transition(
            account, ConnectionStatus.live, actor=actor, detail={"via": "poll"}
        )
        await self._commit(previous_phone_id, account)
        return account

    # -------------------------------------------------- coexistence lifecycle
    async def by_waba(self, waba_id: str) -> WhatsAppAccount | None:
        """Find a connection by its WABA id.

        `account_update` webhooks identify the account by WABA and carry no
        phone number, so `routing.resolve_tenant` — which keys on
        `phone_number_id` — cannot answer them.
        """
        return (
            await self._db.execute(
                select(WhatsAppAccount).where(WhatsAppAccount.waba_id == waba_id)
            )
        ).scalar_one_or_none()

    async def offboarded(self, account: WhatsAppAccount, *, actor: str) -> None:
        """Meta has detached the Cloud API companion. COMMITS.

        Happens when a coexistence restaurant changes phone, reinstalls the
        WhatsApp Business app, or re-registers its number. Meta reconnects it
        automatically once registration finishes, usually within minutes.

        MOVING TO `reconnecting` IS WHAT PAUSES SENDING, and it does so through
        machinery that already exists: the status is absent from `ACTIVE`, so
        `can_send` is False, so `registry.build_channel` hands back a
        `NullChannel`. Meta documents that sends fail during reonboarding, and
        this turns that from a stream of errors into a state anyone can read.

        Only from `live`. An account already suspended or retired has a more
        serious problem than a new handset, and this must not quietly promote
        it into a waiting state.
        """
        if account.status is not ConnectionStatus.live:
            log.info(
                "restaurant %s offboarded while %s; leaving it alone",
                account.restaurant_id, account.status.value,
            )
            return

        await self._transition(
            account,
            ConnectionStatus.reconnecting,
            actor=actor,
            detail={"event": "ACCOUNT_OFFBOARDED", "waba_id": account.waba_id},
        )
        await self._commit(account.phone_number_id, account)
        log.warning(
            "restaurant %s was offboarded by Meta; sends are paused until it "
            "reconnects", account.restaurant_id,
        )

    async def reconnected(self, account: WhatsAppAccount, *, actor: str) -> None:
        """The companion is back. COMMITS.

        Returns to `live` only from `reconnecting`. A `RECONNECTED` for an
        account in any other state is Meta telling us something whose start we
        never recorded, and promoting a suspended or retired account on the
        strength of it would be inventing a recovery.
        """
        if account.status is not ConnectionStatus.reconnecting:
            log.info(
                "restaurant %s reconnected while %s; leaving it alone",
                account.restaurant_id, account.status.value,
            )
            return

        account.last_error = None

        # ⚠️ RE-REGISTRATION INVALIDATES THE FLOW KEY, AND META SAYS SO: public
        # keys must be re-uploaded if the number is re-registered. Coexistence
        # reonboarding — a new phone, a reinstalled app — is exactly that, so
        # the key this account holds is now attached to nothing.
        #
        # The marker is CLEARED rather than the key re-uploaded here. This runs
        # inside a webhook handler with no retry behind it; clearing makes the
        # hourly `repair_flows` pick the account up and do it on a path that
        # already handles a Meta failure without losing the tenant. The tracker
        # is silently broken until then, which is the honest cost — but it is
        # bounded, and the alternative was permanent.
        account.flow_key_uploaded_at = None

        await self._transition(
            account,
            ConnectionStatus.live,
            actor=actor,
            detail={"event": "ACCOUNT_RECONNECTED", "waba_id": account.waba_id},
        )
        await self._commit(account.phone_number_id, account)
        log.info("restaurant %s reconnected; sending resumed", account.restaurant_id)

    # --------------------------------------------------------------- disconnect
    async def deregister(self, account: WhatsAppAccount) -> bool:
        """Hand the number back to the restaurant. README §182.

        ⚠️ **A DIFFERENT ACT FROM `disconnect` BELOW, AND THE ORDER MATTERS.**
        That one retires OUR record; this releases THEIR number at Meta, so
        they can take it elsewhere or bring it back later without a support
        conversation. Terms §12.3 promises the integration is disconnected when
        a restaurant leaves, and a number still registered for Cloud API
        sending on our WABA is not disconnected in the sense the owner cares
        about. Call this first — `disconnect` needs no credentials, and this
        one reads them off the row.

        ⚠️ **A COEXISTENCE NUMBER IS SKIPPED, FOR `register_phone`'S REASON
        POINTING THE OTHER WAY.** That path refuses to REGISTER a number the
        handset still owns, because succeeding "would take the number away from
        the person running their business on it". Here the number was never
        ours to hold: the owner's WhatsApp Business app has it, deregistering
        is not ours to do, and there is nothing to hand back.

        Returns False when there was nothing to do or Meta refused. Never
        raises: a restaurant's teardown must not stall on an asset release.
        """
        if not account.phone_number_id:
            return False
        if account.platform_type and "CLOUD" not in str(account.platform_type).upper():
            log.info(
                "restaurant %s is on %s; leaving the number alone",
                account.restaurant_id, account.platform_type,
            )
            return False
        try:
            creds = crypto.decrypt_json(account.credentials_encrypted)
        except Exception:  # noqa: BLE001 — an undecryptable grant is not fatal
            log.warning(
                "restaurant %s: credentials unreadable, cannot deregister",
                account.restaurant_id,
            )
            return False
        token = creds.get("access_token") or ""
        if not token:
            return False
        return await self._meta().deregister_phone(account.phone_number_id, token)

    async def disconnect(self, account: WhatsAppAccount, *, actor: str) -> WhatsAppAccount:
        """Retire a connection. The row is kept, never deleted.

        Deleting would discard the audit trail and the Meta identifiers, which
        are exactly what is needed to explain later what a restaurant was
        connected to and when.
        """
        await self._transition(account, ConnectionStatus.retired, actor=actor)
        await self._db.commit()
        await self._db.refresh(account)
        return account
