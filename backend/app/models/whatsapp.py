"""How a restaurant is connected to WhatsApp, and through whom.

README §7 sketched `whatsapp_accounts` as "restaurant_id, waba_id,
phone_number_id, access token (encrypted at rest), subscribed_at". This is that
table, widened by what the BSP interim actually needs.

THE COLUMN THAT MATTERS IS `provider`, AND IT IS PER-TENANT.

NOKVO reaches WhatsApp through Gupshup while Meta App Review is pending, and
directly afterwards. If the live provider were a process-wide setting, the
cutover would be a flag day: every restaurant moves at once, on a date chosen
by whoever is deploying, and a single bad tenant rolls everyone back. As a
column it is a per-restaurant decision — one kitchen migrates on a quiet
Tuesday, is watched for a day, and the next follows. Nothing else in this
module is as load-bearing as that one choice.

`meta_business_id` IS THE PORTABILITY ANCHOR.

It records that the WABA lives in the RESTAURANT's own Meta Business portfolio
rather than the BSP's. That is the whole difference between a cutover and a
migration project: a client-owned WABA is moved by adding a second solution
partner and repointing the webhook, while a BSP-owned one requires a real phone
number migration — two-factor disabled, coordination with the losing BSP, and
template re-approval for anything not already APPROVED and GREEN. The migration
preflight refuses to proceed without this column set, so it cannot be assumed.

TWO SUBSCRIPTION COLUMNS, NOT ONE.

README §2's first trap: registering a callback URL and having the account
actually deliver to it are separate facts, and the second is the one that
silently is not true — webhooks failed for hours because the WABA was
subscribed to Meta's own 1P app rather than to NOKVO Dine, with nothing
anywhere reporting a problem. `subscribed_at` records that we called the
subscribe endpoint. `subscription_verified_at` records that we then read the
list back and saw ourselves in it. They are different claims, so they are
different columns, and only the second one is allowed to promote an account to
`live`.
"""

import enum
from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, JSONColumn


class ChannelProvider(str, enum.Enum):
    """Who carries the messages for this tenant."""

    gupshup = "gupshup"
    meta_cloud = "meta_cloud"


class OnboardingMethod(str, enum.Enum):
    """How the WABA came to exist, which decides how it can leave.

    `embedded_signup` — the restaurant's own Meta Business portfolio owns the
    WABA and the BSP is a connected solution partner. Portable.

    `obo` — "on behalf of": the BSP's portfolio owns it. Recorded honestly
    rather than assumed away, because an account onboarded this way needs a
    completely different exit and the preflight must be able to tell.
    """

    embedded_signup = "embedded_signup"
    obo = "obo"


class ConnectionStatus(str, enum.Enum):
    """Where onboarding got to.

    `awaiting_meta` is the long one — the restaurant has opened the signup link
    and is somewhere inside Meta's flow, which can take minutes or days and
    which Gupshup provides no completion webhook for. The reconciler polls
    accounts in this state; every other non-terminal state is short.
    """

    pending = "pending"
    link_sent = "link_sent"
    awaiting_meta = "awaiting_meta"
    live = "live"

    # COEXISTENCE ONLY. A restaurant that changes phone or reinstalls the
    # WhatsApp Business app is automatically offboarded from Cloud API by Meta,
    # which then reconnects it once re-registration finishes — usually within
    # minutes. Meta announces both ends on `account_update`.
    #
    # ITS OWN STATE RATHER THAN `suspended`, because the two need opposite
    # responses. `suspended` means Meta has stopped the account and a human
    # must intervene; this means wait. Collapsing them would put a restaurant
    # whose owner merely bought a new phone into the queue for manual review.
    #
    # Deliberately absent from `ACTIVE`, which is what pauses sending: Meta
    # documents that Cloud API sends FAIL while reonboarding is in progress, so
    # the existing `can_send` chain does exactly the right thing with no new
    # check anywhere.
    reconnecting = "reconnecting"

    suspended = "suspended"
    migrating = "migrating"
    retired = "retired"


# States the reconciler polls. Everything else is terminal or manual.
POLLED = (ConnectionStatus.link_sent, ConnectionStatus.awaiting_meta)

# States in which the tenant can actually send and receive.
ACTIVE = (ConnectionStatus.live, ConnectionStatus.migrating)


def _now() -> datetime:
    return datetime.now(UTC)


class WhatsAppAccount(Base):
    __tablename__ = "whatsapp_accounts"
    __table_args__ = (
        # One connection per restaurant. A second one is not a richer setup, it
        # is an ambiguous answer to "which number does this kitchen use".
        UniqueConstraint("restaurant_id", name="uq_whatsapp_account_restaurant"),
        # THE INBOUND ROUTING KEY. Unique because tenant resolution reads it:
        # two restaurants claiming one phone_number_id would make every message
        # on that number a coin flip between tenants, which is the cross-tenant
        # leak README §7 calls the failure that ends a Tech Provider
        # relationship.
        UniqueConstraint("phone_number_id", name="uq_whatsapp_account_phone_number_id"),
        # The flow endpoint resolves a tenant from this on every request, and
        # two accounts sharing one would make that resolution a coin flip —
        # the cross-tenant leak `routing.py` calls the failure that ends a Tech
        # Provider relationship, in a second place.
        UniqueConstraint("flow_endpoint_token", name="uq_whatsapp_flow_endpoint_token"),
        Index("ix_whatsapp_accounts_status", "status"),
        Index("ix_whatsapp_accounts_provider_app", "provider_app_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    # ⚠️ THE REAL DEFAULT PROVIDER LIVES HERE, not in `settings`. It was
    # `gupshup` while NOKVO reached WhatsApp through a BSP; Meta App Review
    # cleared on 2026-08-26 and every number is Meta Cloud now. There is no
    # `server_default`, so this moves nothing that is already connected — it
    # only decides a row inserted without an explicit provider, which is the
    # case a future creation site would hit silently.
    provider: Mapped[ChannelProvider] = mapped_column(
        Enum(ChannelProvider, name="channel_provider", native_enum=False),
        default=ChannelProvider.meta_cloud,
    )
    onboarding_method: Mapped[OnboardingMethod] = mapped_column(
        Enum(OnboardingMethod, name="onboarding_method", native_enum=False),
        default=OnboardingMethod.embedded_signup,
    )
    status: Mapped[ConnectionStatus] = mapped_column(
        Enum(ConnectionStatus, name="connection_status", native_enum=False),
        default=ConnectionStatus.pending,
    )

    # ------------------------------------------------------------ Meta identity
    #
    # All nullable: a row is created when the restaurant clicks Connect, and
    # every one of these is only known once Meta's side of signup has finished.

    # The restaurant's OWN business portfolio. See the module docstring.
    meta_business_id: Mapped[str | None] = mapped_column(String(64))
    waba_id: Mapped[str | None] = mapped_column(String(64))
    phone_number_id: Mapped[str | None] = mapped_column(String(64))
    # Human-readable, for the console. E.164 with the '+', as Meta returns it —
    # deliberately NOT the same shape as `Restaurant.whatsapp_phone`, which is
    # digits-only because `wa.me/<number>` wants it that way.
    display_phone_number: Mapped[str | None] = mapped_column(String(32))
    verified_name: Mapped[str | None] = mapped_column(String(120))

    # --------------------------------------------------------------- provider
    # Gupshup's app id. Null on the direct-to-Meta path, which has no such thing.
    provider_app_id: Mapped[str | None] = mapped_column(String(64))

    # Fernet-encrypted JSON bundle — app token, access token, whatever a future
    # provider needs. One opaque column rather than one per secret, so adding a
    # provider costs no migration and there is exactly one place a credential
    # could be selected into a log line. See `app/core/crypto.py`.
    credentials_encrypted: Mapped[str | None] = mapped_column(Text)

    # The Gupshup embedded-signup link.
    #
    # CACHED ON PURPOSE, and this is not an optimisation. Gupshup caps link
    # generation at 5 fresh links and 40 regenerations per app; minting one per
    # page load exhausts that during testing, let alone in production. The
    # console reuses this until `embed_link_expires_at` passes.
    embed_link: Mapped[str | None] = mapped_column(Text)
    embed_link_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    # ---------------------------------------------------------- subscriptions
    # Two claims, two columns. See the module docstring.
    subscribed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    subscription_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    # --------------------------------------------------------------- catalog
    #
    # One catalog per WABA is Meta's rule, and each restaurant owns its own
    # WABA (README §36), so this is one catalog per restaurant with no extra
    # tenancy machinery.
    #
    # `catalog_id` is also the TENANCY GUARD on inbound orders: an `order`
    # payload names the catalog it was assembled from, and accepting one that
    # names a different catalog would let another restaurant's cart be priced
    # and cooked here.
    catalog_id: Mapped[str | None] = mapped_column(String(64))
    catalog_connected_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    # Commerce settings (`is_catalog_visible`, `is_cart_enabled`) are separate
    # from the catalog being connected — a connected catalog with the cart
    # switched off renders products a diner cannot order. Two facts, recorded
    # separately, for the same reason `subscribed_at` and
    # `subscription_verified_at` are two columns.
    commerce_enabled_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    # The published (or draft) cart Flow for this tenant. Per-account because a
    # Flow belongs to a WABA, and each restaurant owns its own.
    cart_flow_id: Mapped[str | None] = mapped_column(String(64))
    menu_flow_id: Mapped[str | None] = mapped_column(String(64))

    # The Flow that asks a dish's customization questions. A SECOND FLOW rather
    # than a screen on the cart one: the order flow is published and Meta says a
    # published flow "cannot be deleted or updated afterwards", so adding a
    # screen would mean minting a replacement and repointing `cart_flow_id` —
    # for a screen reached at a different moment, with its own lifecycle and a
    # much higher change rate.
    #
    # Null is the honest representation of "no flow", exactly as `cart_flow_id`
    # is: `CustomizeFlow.offer` checks it and falls back to reply buttons.
    customize_flow_id: Mapped[str | None] = mapped_column(String(64))

    #: The endpoint-backed checkout flow — README §103.
    #:
    #: ⚠️ A SECOND ID RATHER THAN REPOINTING `cart_flow_id`, AND THAT IS THE
    #: FALLBACK. The static flow above is published and needs no endpoint, so
    #: it renders even when this application is down. Making checkout — the one
    #: surface a restaurant cannot trade without — depend on our own uptime is a
    #: regression, and §98 is the proof it is not hypothetical: the tracker was
    #: undecryptable for months unnoticed, because a tracker is secondary.
    #:
    #: The ladder is v2 → static flow → button cart. Null is the honest
    #: representation of "not provisioned", exactly as its siblings are.
    cart_flow_v2_id: Mapped[str | None] = mapped_column(String(64))

    #: The CONSOLIDATED checkout form — options, quantities, address and
    #: confirmation in one flow. README §110.
    #:
    #: A third id rather than repointing the second, for the reason the second
    #: did not repoint the first: v2 is PUBLISHED, and Meta cannot update a
    #: published flow. Keeping both means the ladder degrades one rung at a
    #: time — v3 → v2 → static flow → button cart — instead of failing whole.
    cart_flow_v3_id: Mapped[str | None] = mapped_column(String(64))

    #: The DINE-IN order form — the menu with photographs, the table's shared
    #: cart, and the pay button, in one flow. README §191.
    #:
    #: ⚠️ **A FOURTH ID RATHER THAN REUSING v3's, AND NOT FOR v3's REASON.** v3
    #: got its own because v2 was published and could not be edited. This one is
    #: separate because it is a DIFFERENT FORM for a different question: v2 and
    #: v3 price a cart somebody already built in chat, and this one is where the
    #: cart gets built. They also cannot share screens — `MENU` must be a legal
    #: entry screen, and §119's `INIT` refusal makes that impossible for a
    #: screen anything else navigates into.
    table_flow_id: Mapped[str | None] = mapped_column(String(64))

    #: What Meta says each of the flows above IS — `{"table_flow_id":
    #: "PUBLISHED", "cart_flow_v3_id": "DRAFT", …}`, keyed by the id column's
    #: own name.
    #:
    #: ⚠️ **PER TENANT, BECAUSE "IS IT PUBLISHED" WAS A DEPLOYMENT-WIDE BOOLEAN
    #: AND A FLOW BELONGS TO A WABA (§226).** `ordering_table_flow_published`
    #: decides whether a send carries `mode: draft`, and Meta refuses the
    #: mismatch from both sides — "(#131009) Sending a flow in a draft state
    #: requires setting the mode to 'draft'" one way, and delivery to nobody but
    #: role-holders the other. Every flow is CREATED as a draft and published
    #: deliberately, so with two tenants the single flag is wrong for one of
    #: them. In production it is true while a new tenant's flows are born DRAFT:
    #: the next restaurant onboarded would have had its dine-in form refused at
    #: the wire, which is the symptom §223 started from.
    #:
    #: ⚠️ EMPTY MEANS "NOT OBSERVED", NOT "DRAFT". Nothing is recorded until a
    #: provision, an adoption or a publish says so, and an unrecorded flow falls
    #: back to the deployment flag — so this is additive rather than a cutover.
    #: `published_flow` below is the only thing that should read it.
    flow_status: Mapped[dict | None] = mapped_column(JSONColumn)

    #: ⚠️ THIS TENANT'S OWN FLOW ENDPOINT PATH, AND IT IS WHAT PICKS THE KEY.
    #:
    #: A Flow data-exchange request carries `{encrypted_flow_data,
    #: encrypted_aes_key, initial_vector}` and NOTHING ELSE — no phone number,
    #: no WABA, and `flow_token` only after decryption, which is the thing that
    #: cannot happen until a key has been chosen. So the URL is the only place
    #: tenant identity can live, which is why Meta tells Solution Partners to
    #: "use a dedicated endpoint and an encryption key pair for each WABA".
    #:
    #: A column rather than a value in `credentials_encrypted`, unlike the
    #: private key beside it: this is LOOKED UP on every request, and a lookup
    #: cannot read an encrypted blob. Unguessable and minted per account — the
    #: same discipline as the `/r/` `/t/` `/h/` token URLs in README §70, where
    #: holding the link is the whole of the authentication.
    flow_endpoint_token: Mapped[str | None] = mapped_column(String(64))

    #: When Meta last accepted this number's Flow public key.
    #:
    #: ⚠️ A COLUMN BECAUSE THE REPAIR PASS HAS TO FIND THESE IN SQL. The
    #: private half lives inside `credentials_encrypted`, which no WHERE clause
    #: can read — so without this marker, a tenant holding all three flow ids
    #: and no key would never be selected by `OnboardingReconciler`, which
    #: looks for null flow ids and nothing else. That is exactly the shape of
    #: the bug this whole feature exists to fix: the repair could not see the
    #: thing that needed repairing.
    #:
    #: Two facts, two columns, same reasoning as `subscribed_at` versus
    #: `subscription_verified_at` above — this records that we uploaded, never
    #: that Meta still holds it. A re-registered number silently invalidates
    #: the key, so `_provision_flow_key` reads the signature status back.
    flow_key_uploaded_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    #: The third flow: the diner's order tracker, with a feedback form on its
    #: second screen. Provisioned and published exactly as the two above.
    #:
    #: Null is "no flow", same as its siblings — the tracker is simply not sent
    #: rather than sent broken, which is what an unprovisioned account gets.
    tracking_flow_id: Mapped[str | None] = mapped_column(String(64))

    #: ⚠️ THE ORDERING BOT ANSWERS ON THIS NUMBER. False means it does not.
    #:
    #: The restaurant's own kill switch, flipped from the console's WhatsApp
    #: page. Every inbound diner message is still received, still deduplicated
    #: and still recorded; what stops is the reply. Nobody at NOKVO has to be
    #: involved for an owner to take their WhatsApp back.
    #:
    #: NOT `Restaurant.accepts_orders`, and confusing the two would be
    #: expensive. That one keeps the bot talking and has it decline the order
    #: ("we have paused new orders for a bit"). This one stops the talking.
    #: A kitchen that is slammed wants the first; an owner who wants to run
    #: the conversation by hand wants this.
    #:
    #: It is per ACCOUNT rather than per restaurant because it is a fact about
    #: the WhatsApp channel. The same assistant answers the web chat widget
    #: (`app/chat/api.py`) and this switch deliberately does not touch it.
    bot_enabled: Mapped[bool] = mapped_column(Boolean, default=True)

    # ---------------------------------------------------------------- health
    # Polled from the provider, surfaced in the console. Advisory only: nothing
    # in the send path branches on them, because a stale cached rating must
    # never be the reason a diner's order goes unanswered.
    quality_rating: Mapped[str | None] = mapped_column(String(24))
    messaging_limit: Mapped[str | None] = mapped_column(String(32))

    # `CLOUD_API`, or a value naming the WhatsApp Business APP when the number
    # stayed on the restaurant's handset and was connected through Coexistence.
    # Reported by Meta on the phone number; see `on_business_app` below for
    # what it changes. Nullable because every account onboarded before
    # 2026-08-27 predates it, and a null must read as "we never asked".
    platform_type: Mapped[str | None] = mapped_column(String(32))

    # The provider's last raw status payload, for diagnosing an account stuck
    # mid-onboarding without re-querying and without reading logs.
    last_provider_state: Mapped[dict | None] = mapped_column(JSONColumn)
    last_error: Mapped[str | None] = mapped_column(String(500))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )
    went_live_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    migrated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # Set when the reconciler last looked, so a poll loop restarting does not
    # re-hammer every account at once.
    polled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    @property
    def is_active(self) -> bool:
        return self.status in ACTIVE

    @property
    def can_send(self) -> bool:
        """Enough identity and credentials to actually put a message on the wire."""
        if not self.is_active or not self.phone_number_id:
            return False
        if self.provider is ChannelProvider.gupshup:
            return bool(self.provider_app_id and self.credentials_encrypted)
        return bool(self.credentials_encrypted)

    @property
    def catalog_ready(self) -> bool:
        """Whether a catalog message is worth sending.

        Three independent facts, all required: the connection is live, a
        catalog is connected, and commerce is switched on. Any of them false
        means the bot falls back to interactive lists — losing the catalog
        costs a nicer rendering, never the ability to order.
        """
        return (
            self.is_active
            and bool(self.catalog_id)
            and self.commerce_enabled_at is not None
        )

    @property
    def on_business_app(self) -> bool:
        """Whether the restaurant kept its number on the WhatsApp Business app.

        COEXISTENCE. A working kitchen already has WhatsApp on the counter
        phone, and a number can belong to one WhatsApp account at a time — so
        the ordinary Cloud API path asks them to delete the account they run
        their business on, which is not a conversation a rep can win. Meta's
        answer is to connect the number without freeing it: the owner keeps
        replying by hand in the app, and NOKVO messages at scale on the same
        number.

        DERIVED FROM `platform_type`, WHICH META REPORTS, not from the flag the
        popup hands the browser. Same rule as `waba_id`: the browser is told
        which path the owner took, and the browser is not evidence.

        The practical consequence is one call: a coexistence number is ALREADY
        registered, so `register_phone` must be skipped — it fails on a number
        the handset still owns.
        """
        return bool(self.platform_type) and self.platform_type.upper() != "CLOUD_API"

    @property
    def is_portable(self) -> bool:
        """Whether leaving the current provider is a cutover or a migration.

        A client-owned WABA (embedded signup, with the restaurant's portfolio
        recorded) moves by adding a solution partner. Anything else needs a
        phone-number migration, which is a different runbook entirely.
        """
        return (
            self.onboarding_method is OnboardingMethod.embedded_signup
            and bool(self.meta_business_id)
            and bool(self.waba_id)
        )


class WhatsAppAccountEvent(Base):
    """Append-only audit of every connection state change.

    Same discipline as `order_event_log`. The reason it exists is specific: a
    tenant transfer touches a restaurant's ability to talk to its own
    customers, and "we moved you and it went fine" is not something that can be
    asserted after the fact from a mutable status column. This is the record
    that reconstructs what happened, in order, with who asked for it.

    Never updated, never deleted — a retired connection keeps its whole history.
    """

    __tablename__ = "whatsapp_account_events"
    __table_args__ = (
        Index("ix_whatsapp_account_events_account", "account_id", "id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    account_id: Mapped[int] = mapped_column(
        ForeignKey("whatsapp_accounts.id", ondelete="CASCADE")
    )
    restaurant_id: Mapped[int | None] = mapped_column(
        ForeignKey("restaurants.id", ondelete="SET NULL"), index=True
    )

    # Nullable `from_status`: the first event of a connection has no prior state.
    from_status: Mapped[str | None] = mapped_column(String(24))
    to_status: Mapped[str] = mapped_column(String(24))
    from_provider: Mapped[str | None] = mapped_column(String(24))
    to_provider: Mapped[str | None] = mapped_column(String(24))

    # Who caused it: "reconciler", "console:<user_id>", "migrate-cli", "webhook".
    # A free string rather than an enum — this table must never fail to record
    # something because an actor was not anticipated.
    actor: Mapped[str] = mapped_column(String(64))
    detail: Mapped[dict | None] = mapped_column(JSONColumn)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
