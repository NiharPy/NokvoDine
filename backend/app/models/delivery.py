"""Couriers: who a restaurant can dispatch to, and what happened when it did.

⚠️ `DeliveryStatus` IS NOT `OrderStatus`, AND MUST NEVER BECOME IT.
`app/models/order.py:72` derives `COUNTED` — the set of orders that count for
revenue, analytics and popularity — from the `OrderStatus` enum itself, on the
reasoning that "a literal tuple cannot notice a new state; a derivation cannot
miss one". Adding a courier state to that enum would therefore silently rewrite
the books. A delivery has its own lifecycle, in its own column, and the two
touch only where `dispatch.py` says they do.

THREE TABLES, AND EACH ANSWERS ONE QUESTION.

    courier_accounts   who can this restaurant dispatch to, and are they healthy
    deliveries         what happened to this order, on this attempt
    courier_stats      how often does this courier actually deliver

The third exists so ranking reads one row per provider instead of scanning
history at decision time. A router that has to aggregate every past delivery
before it can choose is a router nobody will leave switched on.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime, timedelta

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, JSONColumn


def _now() -> datetime:
    return datetime.now(UTC)


#: How long a funds-exhausted account is skipped before the dispatcher tries it
#: again on its own. NOT the circuit breaker's `COOLING` (`app/delivery/
#: registry.py`) — a dry wallet is not a courier being down, so
#: `registry.record_failure` is never called for it — but retrying every tick
#: against a wallet already proven empty is pure waste. The console's "I've
#: topped up" probe exists so a restaurant does not have to wait this out.
FUNDS_COOLING = timedelta(minutes=10)


class CourierProvider(str, enum.Enum):
    """Who might carry the food.

    Same shape as `ChannelProvider`. `fake` is a first-class member rather than
    a test-only string: `app/delivery/fake.py` is what the router is developed
    against, and a provider the enum does not know about is one a database
    constraint would refuse in tests but not in production.
    """

    uber_direct = "uber_direct"
    #: An aggregator inside our aggregator — one Pidge quote prices porter,
    #: wefast and shadowfax together. `app/delivery/pidge.py` explains why that
    #: is a feature of the seam rather than a wrinkle in it.
    pidge = "pidge"
    #: Direct, rather than through Pidge — which brokers shadowfax too. Both can
    #: appear in one fan-out, at different prices, and `app/delivery/shadowfax.py`
    #: explains why that is the point rather than a duplicate to collapse.
    #:
    #: ⚠️ NO MIGRATION FOR THIS. `Enum(native_enum=False)` emits a plain VARCHAR
    #: with no CHECK constraint — verified against the live database — so a new
    #: member is storable the moment it is declared. That is a property of THIS
    #: column's definition, not a general truth about enums, and it stops being
    #: true the day someone sets `native_enum=True`.
    shadowfax = "shadowfax"
    fake = "fake"


class DeliveryStatus(str, enum.Enum):
    """Where one dispatch attempt got to.

    `pending` is written in the same transaction as the order's status change;
    everything after it is written by the dispatcher or a webhook.

    The terminal states are `delivered`, `cancelled` and `failed`. `failed`
    means THIS COURIER refused or broke — the order is untouched and another
    attempt may follow, which is why `deliveries` is one row per attempt.
    """

    pending = "pending"
    quoted = "quoted"
    booked = "booked"
    assigned = "assigned"
    picked_up = "picked_up"
    delivered = "delivered"
    cancelled = "cancelled"
    failed = "failed"


#: A dispatch still in play. Used by the partial unique index below and by the
#: dispatcher's candidate query — one definition, so "is this order still being
#: delivered" has one answer.
LIVE: tuple[DeliveryStatus, ...] = (
    DeliveryStatus.pending,
    DeliveryStatus.quoted,
    DeliveryStatus.booked,
    DeliveryStatus.assigned,
    DeliveryStatus.picked_up,
)

#: Reached the end, one way or another.
TERMINAL: tuple[DeliveryStatus, ...] = (
    DeliveryStatus.delivered,
    DeliveryStatus.cancelled,
    DeliveryStatus.failed,
)


class CourierAccount(Base):
    """One restaurant's relationship with one courier."""

    __tablename__ = "courier_accounts"
    __table_args__ = (
        UniqueConstraint(
            "restaurant_id", "provider", name="uq_courier_account_per_provider"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[CourierProvider] = mapped_column(
        Enum(CourierProvider, name="courier_provider", native_enum=False)
    )

    #: Off by default. A courier account that exists is not one a restaurant has
    #: agreed to use — the same distinction `whatsapp_accounts.status` draws
    #: between connected and live.
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)

    #: Fernet-encrypted JSON: client id and secret, the provider's `customer_id`,
    #: and the cached OAuth token with its expiry. One opaque column rather than
    #: one per secret, exactly as `whatsapp_accounts.credentials_encrypted` —
    #: "adding a provider costs no migration and there is exactly one place a
    #: credential could be selected into a log line".
    #:
    #: THE CACHED TOKEN LIVES HERE ON PURPOSE. Uber's access token is valid for
    #: thirty days and their docs warn against fetching one per call; a token
    #: cached in process memory is a token every replica fetches separately.
    credentials_encrypted: Mapped[str | None] = mapped_column(Text)

    #: Where this courier will work, as the provider describes it — city names,
    #: a centre and radius, whatever `covers()` reads. JSON because the shape is
    #: the provider's, not ours.
    coverage: Mapped[dict] = mapped_column(JSONColumn, default=dict)

    # ------------------------------------------------------- circuit breaker
    #
    # ⚠️ IN THE DATABASE, NOT IN MEMORY. There is more than one replica, and an
    # in-process breaker is one that each worker has to learn separately — so a
    # courier that is down gets discovered six times over, once per process,
    # every cooling window. Persisted, it is learned once.
    consecutive_failures: Mapped[int] = mapped_column(Integer, default=0)
    circuit_open_until: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    # ---------------------------------------------------- console connection
    #
    # A restaurant connects this account itself, over HTTP (README §73), rather
    # than through `python -m app.couriers`'s environment-variable discipline.
    # `verified_at` is the console's equivalent of `couriers.py probe`: nothing
    # is stored until the credentials have proven themselves against the real
    # API. `last_error` is the reason shown back — a bad password, a refused
    # quote — never the credentials themselves.
    verified_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_error: Mapped[str | None] = mapped_column(String(500))

    # ------------------------------------------------- this account's callback
    #
    # ⚠️ **ONE URL PER RESTAURANT, BECAUSE THERE IS ONE PIDGE ACCOUNT PER
    # RESTAURANT.** `DELIVERY_CALLBACK_TOKEN` is platform-wide, and it is the
    # right shape for Uber — one app-level account, registered once by us. It is
    # the wrong shape for a provider each restaurant holds its own account with:
    # somebody has to put a URL into THEIR Pidge account, and handing them the
    # platform token would give every tenant a key that pushes a status onto any
    # other tenant's delivery.
    #
    # ⚠️ AND IT IS WHAT MAKES THE LOOKUP TENANT-SAFE. `handle_callback` resolved
    # a delivery by `(provider, external_id)` alone — correct while external ids
    # come from ONE account and are therefore globally unique, and unsound the
    # moment there are many, because a provider's ids need only be unique within
    # an account. A token that names the account lets the lookup say which
    # restaurant it is for instead of trusting an id to be unique across
    # accounts it was never unique across.
    #
    # Null on accounts connected before this existed and on providers that do
    # not need it; minted on connect, and re-mintable without reconnecting.
    callback_token: Mapped[str | None] = mapped_column(String(64), unique=True)

    # ------------------------------------------------------------- the wallet
    #
    # This is a wallet on the PROVIDER'S OWN account — Pidge's, funded by the
    # restaurant directly — not `delivery_wallets` (README §58), which is
    # NOKVO-custodied and Razorpay-funded. The two are unrelated ledgers that
    # happen to share a name; do not let one satisfy a check meant for the
    # other.
    #
    # ⚠️ `funds_exhausted_at` IS SET FROM A BOOKING REFUSAL, NOT A BALANCE READ.
    # No documented Pidge endpoint reports a balance; what is reliable is the
    # provider refusing `POST /order` for lack of funds. Cleared on the next
    # successful booking, or on an explicit "I've topped up" probe.
    funds_exhausted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    #: Once per dip, mirroring `delivery_wallets.low_balance_warned_at` — set
    #: when a WhatsApp warning goes out, cleared with `funds_exhausted_at`.
    funds_warned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: ⚠️ NULL MEANS "WE CANNOT SEE IT", NEVER ZERO. Populated only when this
    #: deployment has a configured Pidge balance endpoint; otherwise the console
    #: says the balance lives on Pidge and funds state is inferred from booking
    #: refusals.
    balance_paise: Mapped[int | None] = mapped_column(BigInteger)
    balance_checked_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    def circuit_open(self, *, now: datetime | None = None) -> bool:
        """Whether this courier is currently out of rotation.

        THE TZINFO COERCION IS NOT DEFENSIVE CLUTTER. Postgres returns an
        aware datetime for a `timestamptz`; SQLite returns a NAIVE one, and
        comparing the two raises `TypeError`. The offline suite runs on SQLite,
        so without this the breaker works in production and explodes in tests —
        or, worse, the other way round. `app/catalog/syncer.py` coerces for the
        same reason.
        """
        if not self.circuit_open_until:
            return False
        until = self.circuit_open_until
        if until.tzinfo is None:
            until = until.replace(tzinfo=UTC)
        return until > (now or _now())

    def funds_on_hold(self, *, now: datetime | None = None) -> bool:
        """Whether a booking was refused for lack of funds too recently to
        retry yet.

        Same tzinfo coercion as `circuit_open`, and the same reason: SQLite
        hands back naive datetimes, Postgres hands back aware ones.

        ⚠️ NOT THE SAME QUESTION AS `circuit_open`. A dry wallet is not a
        courier that is down — no failure was recorded against it — so this is
        read separately, and never feeds `consecutive_failures`.
        """
        if not self.funds_exhausted_at:
            return False
        since = self.funds_exhausted_at
        if since.tzinfo is None:
            since = since.replace(tzinfo=UTC)
        return since + FUNDS_COOLING > (now or _now())


class Delivery(Base):
    """One attempt to get one order to a door."""

    __tablename__ = "deliveries"
    __table_args__ = (
        # ONE LIVE COURIER PER ORDER, and history beside it. The same partial
        # unique index idiom as `uq_active_cart_per_diner`: a second attempt
        # after a failure is a legitimate second row, but two couriers carrying
        # the same food at once is not something a retry should be able to
        # produce.
        Index(
            "uq_live_delivery_per_order",
            "order_id",
            unique=True,
            sqlite_where=text(
                "status IN ('pending','quoted','booked','assigned','picked_up')"
            ),
            postgresql_where=text(
                "status IN ('pending','quoted','booked','assigned','picked_up')"
            ),
        ),
        # The dispatcher's candidate query: live rows, oldest first.
        Index("ix_deliveries_status", "status", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), index=True
    )
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    provider: Mapped[CourierProvider | None] = mapped_column(
        Enum(CourierProvider, name="courier_provider", native_enum=False)
    )
    # NO `index=True` HERE. It would auto-generate `ix_deliveries_status`, which
    # is the name the composite `(status, created_at)` index below already uses
    # — two indexes, one name, and SQLite says so at create time. The composite
    # serves status-only lookups anyway, on its leftmost column.
    status: Mapped[DeliveryStatus] = mapped_column(
        Enum(DeliveryStatus, name="delivery_status", native_enum=False),
        default=DeliveryStatus.pending,
    )

    #: The provider's own id for the booked delivery. Null while `pending`,
    #: because nothing has been booked yet.
    external_id: Mapped[str | None] = mapped_column(String(128))

    # --------------------------------------------------------------- money
    #
    # TWO FEES, AND THE GAP BETWEEN THEM IS THE POINT. `quoted_fee_paise` is
    # what the diner was shown at checkout; `booked_fee_paise` is what the
    # courier actually charged when the order was accepted minutes later.
    # Recording both is what makes "did routing save us money" answerable, and
    # what makes the variance visible rather than absorbed silently.
    quoted_fee_paise: Mapped[int | None] = mapped_column(BigInteger)
    booked_fee_paise: Mapped[int | None] = mapped_column(BigInteger)

    tracking_url: Mapped[str | None] = mapped_column(String(500))
    courier_name: Mapped[str | None] = mapped_column(String(120))
    courier_phone: Mapped[str | None] = mapped_column(String(32))

    pickup_eta: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    dropoff_eta: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: WHY THIS COURIER. The alternatives considered and what each scored, so a
    #: retry does not re-quote and a human can answer the question a week later.
    #: Written once, at selection; never read by the router itself.
    decision: Mapped[dict | None] = mapped_column(JSONColumn)

    attempts: Mapped[int] = mapped_column(Integer, default=0)
    last_error: Mapped[str | None] = mapped_column(String(500))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, index=True
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )
    booked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    order: Mapped["Order"] = relationship("Order", back_populates="deliveries")


class CourierStat(Base):
    """How often a courier actually delivers, per restaurant.

    COUNTERS, NOT A SCAN. `reliability.py` reads one row per provider to rank a
    fan-out; computing the same thing from `deliveries` at decision time would
    put a growing aggregate on the checkout path.

    Scoped per restaurant because reliability is local: a courier that is
    excellent in Banjara Hills and hopeless in Kondapur is two different
    couriers to two different kitchens, and a platform-wide average would hide
    exactly the difference worth acting on.
    """

    __tablename__ = "courier_stats"
    __table_args__ = (
        UniqueConstraint(
            "restaurant_id", "provider", name="uq_courier_stat_per_provider"
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )
    provider: Mapped[CourierProvider] = mapped_column(
        Enum(CourierProvider, name="courier_provider", native_enum=False)
    )

    #: Booked is the denominator of reliability: of the deliveries this courier
    #: agreed to carry, how many arrived. A refused quote is not a failure —
    #: it never became a promise.
    booked: Mapped[int] = mapped_column(Integer, default=0)
    delivered: Mapped[int] = mapped_column(Integer, default=0)
    cancelled: Mapped[int] = mapped_column(Integer, default=0)
    failed: Mapped[int] = mapped_column(Integer, default=0)

    #: Sum and count rather than an average, so the mean can be recomputed at
    #: any window without storing every row.
    pickup_eta_minutes_total: Mapped[float] = mapped_column(Float, default=0.0)
    pickup_eta_samples: Mapped[int] = mapped_column(Integer, default=0)

    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )
