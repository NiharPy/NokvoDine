"""Orders and their line items.

`OrderItem` is a **snapshot**, not a live foreign key to `MenuItem`. Editing a
menu price next week must not retroactively rewrite last week's bill.

Every money column is integer paise, and the four of them are stored rather
than recomputed so a historical bill always reproduces exactly what the diner
was shown on WhatsApp.
"""

import enum
from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Enum,
    Float,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, JSONColumn


class OrderStatus(str, enum.Enum):
    """Where an order is in the kitchen.

    `preparing` and `out_for_delivery` were added 2026-08-18. With only
    new/completed/cancelled, the honest answer to "where's my order" was "it has
    been received" right up until it was marked done — which is no answer at all
    for food, and made `order_status` a question the bot could not usefully
    handle.

    The order here is load-bearing: `LIFECYCLE` below indexes it to decide what
    "advance this order" means, and `OrderService._ALLOWED` is derived from it.
    Inserting a state means inserting it in the right place.
    """

    #: Placed, priced and waiting for the diner's money. **The kitchen cannot
    #: see it.** Added 2026-09-15 with diner payments: an order has to exist
    #: before it can be paid for — it is what mints the `dk…` gateway id and
    #: what the payment webhook comes back to — but it is not an order anybody
    #: should cook.
    #:
    #: ⚠️ **DELIBERATELY OUTSIDE `LIFECYCLE`.** It is not a step in the kitchen's
    #: path; it is what happens before that path starts. Putting it in would
    #: have swept it into `COUNTED` and `IN_FLIGHT` by derivation — see the
    #: comments on both — and an abandoned unpaid cart would have counted as
    #: revenue and answered "yes" to "do I have an order in progress".
    pending_payment = "pending_payment"
    new = "new"
    preparing = "preparing"
    #: The food exists and is waiting for somebody to carry it. Added
    #: 2026-08-30 for the restaurant's own rider: `ready` is what the kitchen
    #: taps and what puts a link on a delivery partner's phone, and
    #: `out_for_delivery` is what the RIDER taps when they actually leave. One
    #: state cannot mean both, and before this it had to.
    #:
    #: A kitchen that never taps it is unaffected — `_ALLOWED` permits forward
    #: skips, so `preparing -> out_for_delivery` is exactly as legal as it was.
    ready = "ready"
    out_for_delivery = "out_for_delivery"
    completed = "completed"
    cancelled = "cancelled"


# The forward path a normal order walks. Excludes `cancelled`, which is an exit
# rather than a step, so "what comes next" never suggests cancelling.
LIFECYCLE: tuple[OrderStatus, ...] = (
    OrderStatus.new,
    OrderStatus.preparing,
    OrderStatus.ready,
    OrderStatus.out_for_delivery,
    OrderStatus.completed,
)

# Orders that HAPPENED — everything a cancellation did not undo.
#
# Derived from the enum rather than listed, and that is the whole point. This
# was previously spelled `COUNTED = (new, completed)` inside
# `app/api/analytics.py`, written when those were the only non-cancelled
# states. `preparing` and `out_for_delivery` were added on 2026-08-18 (README
# §27) and nothing updated it, so from that day the console quietly left every
# order currently in the kitchen out of its revenue, its order count and its
# top-items list.
#
# A literal tuple cannot notice a new state; a derivation cannot miss one. Any
# question of the form "did this order count?" — revenue, analytics, popularity
# — asks here, so there is one answer to keep true.
#: States in which an order is not yet an order — placed, but not paid for and
#: never shown to a kitchen. Named rather than inlined so the three derivations
#: below cannot disagree about what "real" means.
#:
#: ⚠️ A CART ABANDONED AT THE PAYMENT PAGE SITS HERE FOREVER. That is the whole
#: reason this set exists: `COUNTED` used to mean "not cancelled", which would
#: have booked every abandoned checkout as revenue the moment diner payments
#: shipped.
NOT_PLACED: frozenset[OrderStatus] = frozenset({OrderStatus.pending_payment})

COUNTED: tuple[OrderStatus, ...] = tuple(
    s for s in OrderStatus
    if s is not OrderStatus.cancelled and s not in NOT_PLACED
)

# Orders that are HAPPENING RIGHT NOW — placed, not finished, not cancelled.
#
# Derived, for exactly the reason `COUNTED` above is. This was spelled as the
# literal `(new, preparing, out_for_delivery)` in three places —
# `app/orders/lifecycle.py` twice and `app/onboarding/migrate.py` once — and
# adding `ready` on 2026-08-30 would have silently dropped a cooked order out
# of all three: a diner asking to cancel would have been told "you don't have
# an order in progress", and a BSP migration would have run under live food.
# The same bug `COUNTED` was rewritten to make impossible, in a second shape.
#
# `completed` is excluded as the end of the line and `cancelled` by not being in
# `LIFECYCLE` at all.
IN_FLIGHT: tuple[OrderStatus, ...] = tuple(
    s for s in LIFECYCLE if s is not OrderStatus.completed
)

# What a diner is told. The enum values are wire format and appear in events and
# the console; these are the words that reach a phone.
STATUS_LABELS: dict[OrderStatus, str] = {
    OrderStatus.pending_payment: "waiting for payment",
    OrderStatus.new: "received, waiting for the kitchen to start",
    OrderStatus.preparing: "being cooked now",
    OrderStatus.ready: "ready, waiting to be picked up",
    OrderStatus.out_for_delivery: "out for delivery",
    OrderStatus.completed: "delivered",
    OrderStatus.cancelled: "cancelled",
}


class FulfilmentMode(str, enum.Enum):
    """How the food reaches the diner.

    ⚠️ **READ, NEVER INFERRED.** A takeaway order and a delivery order whose
    address nobody could geocode both end up with a null
    `delivery_address_text` — `app/chat/places.py` insists a deployment with no
    Places key must still take orders. Deriving the mode from "is the address
    null" would therefore read a failure as a choice, and would tell a diner
    waiting at home to come and collect their dinner. The column says which was
    decided; nothing works it out.

    ⚠️ **AND IT IS THE DISCRIMINATOR FOR A ₹0 DELIVERY LINE, WHICH NOW HAS THREE
    MEANINGS.** "not priced yet" (no address, rate known), "free" (rate is 0)
    and "nobody is delivering this" all carry `delivery_paise == 0`.
    `CartTotals.unpriced_delivery` already separated the first two; any surface
    that reads the zero alone now has three cases and no way to tell them apart.

    Defaults to `delivery` everywhere it is stored, so every row written before
    takeaway existed means what it always meant.
    """

    delivery = "delivery"
    #: The diner collects from the restaurant. No address, no rider, no
    #: delivery charge — and `out_for_delivery` is never reached, because
    #: nothing goes out.
    takeaway = "takeaway"
    #: The diner is sitting in the restaurant, at a table they scanned (§190).
    #: Like `takeaway` there is no address, no rider and no delivery charge —
    #: and `ready` is the moment staff carry the food over rather than the
    #: moment somebody is told to come and get it.
    #:
    #: ⚠️ **THIS VALUE NEEDED NO MIGRATION, AND IT IS NOT LUCK.**
    #: `a94f1c7d3e28_takeaway_fulfilment.py` chose `native_enum=False`
    #: specifically so that "adding `dine_in` later" would be a code change —
    #: SQLAlchemy 2.0 defaults `create_constraint=False`, so the column is a
    #: plain VARCHAR with no CHECK to amend. It fits because the column was
    #: sized from `"delivery"` at 8 characters and this is 7; a longer name
    #: would have needed an ALTER after all.
    dine_in = "dine_in"


class CancelledBy(str, enum.Enum):
    """Who ended the order.

    Recorded because without it a cancellation is unanalysable after the fact,
    and the three cases need very different responses: a diner changing their
    mind is normal, a restaurant rejecting is a supply problem, and the system
    cancelling means nobody answered in time — which is the one worth counting.
    """

    diner = "diner"
    restaurant = "restaurant"
    system = "system"


# Fixed reasons a restaurant may reject with. A list rather than free text
# because the reason reaches the DINER, and "cancelled" on its own invites a
# phone call — while a typed-in reason invites one that should not be sent.
class RejectionReason(str, enum.Enum):
    out_of_stock = "out_of_stock"
    too_busy = "too_busy"
    closing = "closing"
    cannot_deliver = "cannot_deliver"
    other = "other"


REJECTION_WORDING: dict[RejectionReason, str] = {
    RejectionReason.out_of_stock: "they've run out of something in this order",
    RejectionReason.too_busy: "the kitchen is too busy right now",
    RejectionReason.closing: "the kitchen is closing for the day",
    RejectionReason.cannot_deliver: "they can't deliver to that address",
    RejectionReason.other: "they can't take this one right now",
}

# What the diner is told when nobody answered in time. Not a RejectionReason:
# the restaurant did not reject it, they simply never looked.
NO_RESPONSE_WORDING = "the restaurant didn't confirm it in time"


assert set(REJECTION_WORDING) == set(RejectionReason), (
    "every rejection reason needs diner-facing wording: "
    f"missing {set(RejectionReason) - set(REJECTION_WORDING)}"
)


def next_status(current: OrderStatus) -> OrderStatus | None:
    """The one step forward from here, or None at the end of the line.

    The console drives its single "advance" button from this, so the UI cannot
    offer a transition `OrderService` will refuse — which is precisely the bug
    the old two-state toggle had.
    """
    if current not in LIFECYCLE:
        return None
    index = LIFECYCLE.index(current)
    return LIFECYCLE[index + 1] if index + 1 < len(LIFECYCLE) else None


#: The same statuses, for an order the diner is collecting.
#:
#: ⚠️ **A SECOND MAP, NOT A `.replace()` ON THE FIRST.** Three of the seven
#: differ and two of them differ in ways no substitution would reach: `ready`
#: reads "waiting to be picked up", which is true of a RIDER today and reads
#: almost-right for a collection while meaning the wrong thing, and `completed`
#: reads "delivered" for food nobody delivered. Wording that is nearly correct
#: is the kind a reviewer skims past.
#:
#: ⚠️ `out_for_delivery` IS STILL HERE AND IS NOT REACHABLE. Takeaway skips it —
#: `new → preparing → ready → completed`, and `_ALLOWED` permits the forward
#: skip. It carries wording anyway because the completeness assert below demands
#: every status have some, and because an order dragged there by a console bug
#: must still say something a diner can read rather than raising a KeyError at
#: them.
TAKEAWAY_STATUS_LABELS: dict[OrderStatus, str] = {
    OrderStatus.pending_payment: "waiting for payment",
    OrderStatus.new: "received, waiting for the kitchen to start",
    OrderStatus.preparing: "being cooked now",
    OrderStatus.ready: "ready for you to collect",
    OrderStatus.out_for_delivery: "on its way",
    OrderStatus.completed: "collected",
    OrderStatus.cancelled: "cancelled",
}


#: The same states, for somebody sitting in the dining room (§190).
#:
#: ⚠️ **"READY" IS WHERE THE THREE MODES GENUINELY DIVERGE.** A delivery is "on
#: its way", a collection is "ready for you to collect", and a diner at table 7
#: is about to have it put in front of them — telling them to come and collect
#: food they are sitting next to is the mistake this table exists to prevent.
#:
#: `out_for_delivery` is unreachable on this path, as it is for a collection,
#: and carries wording for the same reason that one does: the assert below
#: demands every state be answerable, and a state nobody can reach is still a
#: state somebody could put an order into by hand.
DINE_IN_STATUS_LABELS: dict[OrderStatus, str] = {
    OrderStatus.pending_payment: "waiting for payment",
    OrderStatus.new: "received, waiting for the kitchen to start",
    OrderStatus.preparing: "being cooked now",
    OrderStatus.ready: "coming to your table",
    OrderStatus.out_for_delivery: "on its way",
    OrderStatus.completed: "served",
    OrderStatus.cancelled: "cancelled",
}


def status_label(order) -> str:
    """What to call this order's state, in the diner's own terms.

    ⚠️ TAKES THE ORDER, NOT THE STATUS, and that is the whole reason it exists.
    Every caller had `STATUS_LABELS[order.status]` and every one of them had the
    order in hand — so the mode was always available and only the lookup had to
    learn about it. A second argument would have been a second thing for each
    call site to remember.
    """
    mode = getattr(order, "fulfilment_mode", None)
    labels = {
        FulfilmentMode.takeaway: TAKEAWAY_STATUS_LABELS,
        FulfilmentMode.dine_in: DINE_IN_STATUS_LABELS,
    }.get(mode, STATUS_LABELS)
    return labels[order.status]


assert set(TAKEAWAY_STATUS_LABELS) == set(OrderStatus), (
    "every status needs collection wording too: "
    f"missing {set(OrderStatus) - set(TAKEAWAY_STATUS_LABELS)}"
)

assert set(DINE_IN_STATUS_LABELS) == set(OrderStatus), (
    "every status needs dine-in wording too: "
    f"missing {set(OrderStatus) - set(DINE_IN_STATUS_LABELS)}"
)

assert set(STATUS_LABELS) == set(OrderStatus), (
    "every status needs diner-facing wording: "
    f"missing {set(OrderStatus) - set(STATUS_LABELS)}"
)


class Order(Base):
    __tablename__ = "orders"

    # ⚠️ **THE PAYMENT IDEMPOTENCY, AND IT IS THE DATABASE'S JOB RATHER THAN
    # THIS CODE'S.** A redelivered Cashfree webhook is the ordinary case — they
    # retry anything they are told failed — and the browser return can arrive
    # alongside it. Both constraints are partial in effect because NULL repeats
    # freely in SQL, so every unpaid order coexists happily while any two paid
    # ones cannot claim the same money. Same reasoning as `uq_campaign_txnid`.
    __table_args__ = (
        UniqueConstraint("payment_txnid", name="uq_order_payment_txnid"),
        UniqueConstraint("gateway_payment_id", name="uq_order_gateway_payment"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    # The ND###### code the diner is given on WhatsApp (agent.py:place_order).
    code: Mapped[str] = mapped_column(String(16), unique=True, index=True)
    diner_wa_id: Mapped[str] = mapped_column(String(32), index=True)
    diner_name: Mapped[str | None] = mapped_column(String(120))

    status: Mapped[OrderStatus] = mapped_column(
        Enum(OrderStatus, name="order_status", native_enum=False),
        default=OrderStatus.new,
        index=True,
    )

    subtotal_paise: Mapped[int] = mapped_column(BigInteger)
    tax_paise: Mapped[int] = mapped_column(BigInteger)

    #: Whether `tax_paise` was EXTRACTED from the menu price rather than
    #: added to it — `restaurants.prices_include_gst` at the moment this
    #: order was placed.
    #:
    #: ⚠️ **SNAPSHOT, NOT A JOIN.** The tax invoice's taxable value is
    #: `subtotal − tax` for an inclusive menu and `subtotal` for an
    #: exclusive one. Reading the restaurant's CURRENT flag at invoice
    #: time would restate a document every time somebody flipped a
    #: switch — the same reason `delivery_address_text` and
    #: `invoices.tax_rate_percent` are frozen copies.
    tax_included: Mapped[bool] = mapped_column(Boolean, default=False)
    delivery_paise: Mapped[int] = mapped_column(BigInteger)

    #: Delivery or takeaway, frozen at placement like every other figure on this
    #: row. See `FulfilmentMode`: it is read, never inferred from the address.
    #:
    #: `server_default` as well as `default`, so the hundreds of rows written
    #: before takeaway existed read as `delivery` rather than null — the same
    #: reasoning `service_paise` states directly above, and for the same reason:
    #: a null here would make every downstream branch three-valued.
    fulfilment_mode: Mapped[FulfilmentMode] = mapped_column(
        Enum(FulfilmentMode, name="fulfilment_mode", native_enum=False),
        default=FulfilmentMode.delivery,
        server_default=text("'delivery'"),
        index=True,
    )

    #: Which sitting this round belongs to, on a dine-in order (§190).
    #:
    #: ⚠️ **THE ORDER STILL CARRIES ONE `diner_wa_id`, AND IT IS WHOEVER PAID.**
    #: Different rounds at one table are legitimately paid by different friends,
    #: so "whoever tapped Pay for this round" is the accurate answer and
    #: inventing a fixed host would misattribute every round the host did not
    #: pay for. This column is what groups those rounds back into one visit —
    #: for the kitchen board, and for a bill somebody asks about afterwards.
    #:
    #: NULL on every delivery and collection order, which is every order placed
    #: before §190.
    table_sitting_id: Mapped[int | None] = mapped_column(
        ForeignKey("table_sittings.id", ondelete="CASCADE"), index=True
    )

    #: Loaded with the order, for `table_label`'s reason directly below.
    #: NULL on every delivery and collection order, so this costs those one
    #: `IN ()` that matches nothing rather than a join.
    table_sitting: Mapped["TableSitting | None"] = relationship(  # noqa: F821
        lazy="selectin"
    )

    #: ⚠️ NOKVO'S REVENUE, NOT THE RESTAURANT'S. Its own column rather than part
    #: of the total, because §65 issues the tax invoice in the RESTAURANT's name
    #: under the RESTAURANT's GSTIN — this has to be separable at invoice time
    #: or it lands inside somebody else's taxable turnover.
    #:
    #: `server_default="0"` so every order placed before this existed reads as
    #: zero rather than null: they genuinely were not charged it, and a null
    #: would make `sum()` over a month's revenue return null.
    service_paise: Mapped[int] = mapped_column(BigInteger, default=0)

    #: WHETHER THE RESTAURANT PAID THE FEE ABOVE INSTEAD OF THE DINER.
    #:
    #: ⚠️ **`service_paise` IS NOKVO'S CUT EITHER WAY. THIS SAYS WHOSE POCKET
    #: IT CAME OUT OF**, and the difference is visible only in `total_paise`:
    #:
    #:     False   total = subtotal + tax + delivery + fee   diner paid it
    #:     True    total = subtotal + tax + delivery         restaurant paid it
    #:
    #: — where `fee` is this order's own, ₹7.50 delivered and ₹5 collected since
    #: §187, which is `service_paise` directly above and never a constant.
    #:
    #: In both cases `restaurant_share_paise()` is `total − service`, so the
    #: money arithmetic never had to learn about this flag — see
    #: `app/orders/payments.py`. What DOES have to read it is anything that
    #: shows the diner a number or a sentence: a fee they were not charged must
    #: not appear on their receipt, their tax invoice, or in a message about
    #: refunds. Use `diner_fee_paise` for that rather than branching again.
    #:
    #: ⚠️ **FROZEN AT PLACEMENT, LIKE EVERY OTHER FIGURE ON THIS ROW.** The
    #: restaurant's switch is today's answer; this is what was true when the
    #: money changed hands. Reading the restaurant's flag when rendering a
    #: six-week-old receipt would restate a settled bill — the same reasoning
    #: `tax_included` states above, and for the same reason.
    #:
    #: `server_default` as well as `default`, so every order placed before this
    #: existed reads as False rather than null: they genuinely did charge the
    #: diner, and a null would make every downstream branch three-valued.
    fee_borne_by_restaurant: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=text("false"), nullable=False
    )

    total_paise: Mapped[int] = mapped_column(BigInteger)

    @property
    def table_label(self) -> str | None:
        """What the kitchen calls the table this round came from, or None.

        ⚠️ **THE LABEL RATHER THAN THE ID, BECAUSE A PERSON READS IT.** "Table
        7" is what a waiter carries a plate to; an id would make the console
        join through two tables to render one badge, and the board is built from
        a single query by design (`app/api/orders.py:list_orders`).

        Serialised onto `OrderOut`, which is why the two relationships it walks
        are `lazy="selectin"` — a lazy load here would raise `MissingGreenlet`
        inside Pydantic, long after the request that caused it.
        """
        sitting = self.table_sitting
        return sitting.table.label if sitting is not None else None

    @property
    def diner_fee_paise(self) -> int:
        """What the DINER was charged in platform fee. Zero when the kitchen ate it.

        ⚠️ **EVERY DINER-FACING SURFACE READS THIS, NEVER `service_paise`.** The
        receipt, the tax invoice and the cancellation message are all statements
        about what this person paid, and `service_paise` is a statement about
        what NOKVO earned. They are the same number on most orders and
        different on exactly the ones this property exists for.
        """
        return 0 if self.fee_borne_by_restaurant else int(self.service_paise or 0)

    # ---------------------------------------------------------- the money
    #
    # ⚠️ **BEFORE THIS, A DINER'S MONEY NEVER MOVED.** Orders were quoted,
    # snapshotted and settled off-platform; `Order` carried five money columns
    # and no payment state at all. These are what make "has this been paid for"
    # a question with an answer.

    #: Our id at the gateway, `dk…`, minted once and echoed back by the webhook.
    #: Unique because it is the key the webhook routes on — two orders sharing
    #: one would apply a payment to whichever was found first.
    payment_txnid: Mapped[str | None] = mapped_column(String(40))
    #: Cashfree's id for the payment. ⚠️ UNIQUE, AND THAT CONSTRAINT IS THE
    #: IDEMPOTENCY. A redelivered webhook is the ordinary case, not the
    #: exception, and the database refusing the second insert is cheaper and
    #: more reliable than any check-then-write this code could perform.
    gateway_payment_id: Mapped[str | None] = mapped_column(String(64))
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: When the restaurant's share was sent on. ⚠️ NULL IS LOAD-BEARING: a
    #: refund before the split goes straight back to the diner's own
    #: instrument, and one after it has to be clawed back out of a settlement.
    #: `app/orders/service.py` reads this to tell those two cases apart.
    split_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: Our refund id, derived from the order code so a retried rejection asks
    #: for the SAME refund rather than a second one.
    refund_id: Mapped[str | None] = mapped_column(String(40))
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: Why a refund has not happened, kept verbatim from the gateway. A failed
    #: refund is money owed to a person, so it must not vanish into a log line.
    refund_error: Mapped[str | None] = mapped_column(String(500))
    #: What we asked the gateway to give back, in paise. **Decided once, at the
    #: moment of cancellation, and then spent rather than recomputed.**
    #:
    #: ⚠️ IT CANNOT BE DERIVED AT REFUND TIME, AND A RETRY IS WHY.
    #: `refund_id_for` is deterministic and Cashfree is idempotent on it, so a
    #: retry that arrives at a DIFFERENT figure is either silently ignored or
    #: an error — and both of those are a diner owed money nobody can see.
    #: Recomputing would also read `cancelled_by` and `service_paise` as they
    #: are NOW, when what is owed was fixed by what was true THEN.
    #:
    #: NULL means "cancelled before this column existed", and
    #: `refundable_paise` falls back to the full total for those — the
    #: behaviour they were cancelled under.
    refund_amount_paise: Mapped[int | None] = mapped_column(BigInteger)

    # ------------------------------------------------------ where it is going
    #
    # SNAPSHOTTED, NOT JOINED, for the same reason `OrderItem` copies `name` and
    # `price_paise` instead of reading them back off `menu_items`: a diner who
    # edits "Home" next month must not silently rewrite where last month's order
    # went. `diner_address_id` is kept for provenance and is deliberately
    # nullable and deliberately not read for display.
    #
    # NULLABLE THROUGHOUT, because orders placed before this existed have no
    # address and inventing one would be worse than admitting it. The stdlib
    # demo agent (README §5/§6) also still places orders without one; the
    # WhatsApp navigation path is what requires an address, not this column.
    delivery_address_text: Mapped[str | None] = mapped_column(String(300))

    # The structured parts, when something authoritative supplied them. Same
    # shape as `DinerAddress`'s columns and the same idiom as
    # `CartItem.customizations` — a small, read-mostly bag that the console
    # renders and nothing queries by.
    delivery_address: Mapped[dict | None] = mapped_column(JSONColumn)

    # Written only from a geocoded address. Null is the normal state for an
    # address a diner typed and nothing resolved, and every consumer must treat
    # it as "no distance check possible" rather than as an error.
    delivery_lat: Mapped[float | None] = mapped_column(Float)
    delivery_lng: Mapped[float | None] = mapped_column(Float)

    diner_address_id: Mapped[int | None] = mapped_column(
        ForeignKey("diner_addresses.id", ondelete="SET NULL")
    )

    # ------------------------------------------------- the diner's own link
    #
    # HASHED, NEVER STORED PLAIN — the `login_codes.code_hash` idiom, via
    # `app/self_delivery/tokens.py`. This opens a page showing where the order
    # is and where the rider is, so a database read must not hand somebody
    # else's dinner to a reader.
    #
    # ⚠️ IT LIVES ON THE ORDER, NOT ON THE RUN, and that is forced rather than
    # chosen: the diner is sent this the moment the restaurant ACCEPTS, and no
    # run exists until the food is `ready` — which may be twenty minutes later,
    # or never. Nullable because every order placed before this existed has no
    # token, and the two placement paths that collect no address never mint one.
    tracking_token_hash: Mapped[str | None] = mapped_column(
        String(64), unique=True, index=True
    )

    # Lets seeded rows be cleared with one DELETE once real orders arrive.
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, index=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True
    )
    # When the restaurant took responsibility for it. NULL means they never did,
    # which is what the SLA sweeper looks for — and the only condition under
    # which it may auto-cancel.
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    # Set together, or not at all.
    cancelled_by: Mapped[CancelledBy | None] = mapped_column(
        Enum(CancelledBy, name="cancelled_by", native_enum=False)
    )
    cancellation_reason: Mapped[str | None] = mapped_column(String(200))

    # Raised once when the SLA half-time passes, so the warning is sent exactly
    # once however often the sweeper ticks. A timestamp rather than a flag
    # because "when were they warned" is the question asked after a complaint.
    sla_warned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


    #: When the owner was told this order was sitting unaccepted.
    #:
    #: ⚠️ EXACTLY-ONCE, AND THAT IS THE WHOLE POINT OF THE COLUMN. The sweeper
    #: runs forever; without a stamp an order left at `new` overnight costs a
    #: WhatsApp conversation per tick and teaches an owner to mute NOKVO. Null
    #: means "not yet chased", never "chase again".
    owner_alerted_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )

    #: Every dispatch attempt, oldest first. A LIST because a second courier
    #: after a failed one is a second attempt, not a correction of the first —
    #: `app/models/delivery.py` keeps the history and a partial unique index
    #: stops two of them being live at once.
    #:
    #: String-named on purpose: `order.py` must not import `delivery.py`, or
    #: the enum this file derives `COUNTED` from would gain a courier-shaped
    #: import cycle. SQLAlchemy resolves the name at mapper configuration.
    deliveries: Mapped[list["Delivery"]] = relationship(
        "Delivery",
        back_populates="order",
        cascade="all, delete-orphan",
        order_by="Delivery.created_at",
    )

    #: Every attempt by the restaurant's OWN rider, oldest first. String-named
    #: for the identical reason `deliveries` is: this module must not import a
    #: delivery module, or the enum `COUNTED` derives from acquires a courier-
    #: shaped import cycle.
    runs: Mapped[list["DeliveryRun"]] = relationship(
        "DeliveryRun",
        cascade="all, delete-orphan",
        order_by="DeliveryRun.created_at",
    )

    @property
    def run(self):
        """The current rider attempt — the last one — or None.

        ⚠️ RETURNS None WHEN THE COLLECTION WAS NOT EAGERLY LOADED, exactly as
        `delivery` below and for exactly the same reason: every session here is
        async, and a lazy load reached during Pydantic serialisation raises
        `MissingGreenlet` from inside the response encoder, where the traceback
        names neither the query nor the endpoint.
        """
        from sqlalchemy import inspect

        if "runs" in inspect(self).unloaded:
            return None
        return self.runs[-1] if self.runs else None

    @property
    def delivery(self):
        """The current dispatch attempt — the last one — or None.

        ⚠️ RETURNS None WHEN THE COLLECTION WAS NOT EAGERLY LOADED, rather than
        lazy-loading it. Every session here is async, and a lazy load reached
        during Pydantic serialisation raises `MissingGreenlet` from inside the
        response encoder, where the traceback names neither the query nor the
        endpoint. The console's queries carry `selectinload(Order.deliveries)`;
        the many other places that load an `Order` — the cart pipeline, the
        notifier, the SLA sweeper — neither ask for this nor pay for it.
        """
        from sqlalchemy import inspect

        if "deliveries" in inspect(self).unloaded:
            return None
        return self.deliveries[-1] if self.deliveries else None


class OrderItem(Base):
    __tablename__ = "order_items"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    order_id: Mapped[int] = mapped_column(
        ForeignKey("orders.id", ondelete="CASCADE"), index=True
    )

    # Kept for reporting only. Nullable and ON DELETE SET NULL, because
    # deleting a menu item must never delete order history.
    menu_item_id: Mapped[int | None] = mapped_column(
        ForeignKey("menu_items.id", ondelete="SET NULL")
    )

    # The snapshot. These are what the bill was made of.
    name: Mapped[str] = mapped_column(String(120))
    price_paise: Mapped[int] = mapped_column(BigInteger)
    qty: Mapped[int] = mapped_column(Integer, default=1)

    #: Who ordered this line, on a dine-in round (§190).
    #:
    #: ⚠️ **SNAPSHOTTED FOR THE REASON EVERY OTHER COLUMN ON THIS ROW IS.** The
    #: kitchen ticket prints "Biryani ×1 · Nihar" so a plate reaches the right
    #: person at a table of six, and this row already copies `name`,
    #: `price_paise`, `options` and `spice` rather than joining to the menu
    #: because an order is historical. A ticket reprinted after the cart is gone
    #: would silently lose the attribution if it were read through `cart_items`.
    #:
    #: The WhatsApp id as well as the name, because a profile name is whatever
    #: the diner set it to and may be absent — the id is what a staff member can
    #: actually match against a phone if two people at a table share a name.
    #:
    #: NULL on every delivery and collection line: the whole order has one
    #: diner, named on the order itself.
    ordered_by_name: Mapped[str | None] = mapped_column(String(120))
    ordered_by_wa_id: Mapped[str | None] = mapped_column(String(32))

    # KEPT, THOUGH GROUPS SUBSUME IT. `spice` was the only customization this
    # column could ever hold, and it is read by the `order.placed` outbox
    # payload (`app/orders/events.py`, SCHEMA_VERSION 1), by reorder
    # (`app/orders/lifecycle.py`), by the console, by the diner API, and by the
    # stdlib demo agent at the repo root — which README §5/§6 freeze. It is now
    # written FROM the spice group rather than instead of it, so all five keep
    # working while the general mechanism carries everything else.
    spice: Mapped[str | None] = mapped_column(String(16))

    # The chosen options, copied at order time — the same snapshot
    # `cart_items.options` holds:
    #   [{"group": "Sauces", "name": "Peri peri", "price_paise": 4000}, …]
    #
    # THIS COLUMN IS WHY THE ORDER STOPPED BEING LOSSY. Until it existed,
    # `app/orders/service.py` projected the cart's whole customization dict down
    # to one `spice` string, and every other choice a diner made was silently
    # dropped between paying for it and the kitchen reading the ticket.
    options: Mapped[list | None] = mapped_column(JSONColumn)

    # What those options added, per unit. Separate from `price_paise` for the
    # same reason `CartItem` keeps them apart: the dish price and the add-on
    # price are different facts, and a bill that cannot tell them apart cannot
    # be explained to a diner who asks.
    options_paise: Mapped[int] = mapped_column(BigInteger, default=0)

    order: Mapped["Order"] = relationship(back_populates="items")

    @property
    def line_total_paise(self) -> int:
        """What this line cost, options included. Mirrors `CartItem`.

        The two must agree exactly — this is the bill for the cart the diner
        was shown, and a line that totals differently after checkout is the
        worst possible place to find a rounding or an omission.
        """
        return (self.price_paise + (self.options_paise or 0)) * self.qty
