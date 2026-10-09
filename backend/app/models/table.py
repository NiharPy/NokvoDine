"""A table a diner can sit at, the code printed on it, and who is sitting there.

README §189 (the table and its code) and §190 (the sitting). A
`RestaurantTable` is a physical table with a QR sticker on it; scanning that
sticker is how a diner's first message says which table they are at, which
`app/dine_in/codes.py` explains. A `TableSitting` is one group's visit to it,
and a `TableSittingMember` is one phone in that group.

⚠️ **THE CODE IS STORED IN PLAINTEXT, AND THAT IS NOT AN OVERSIGHT.** It is
printed on furniture. See `app/dine_in/codes.py` for why this is the opposite
of every token in `app/self_delivery/tokens.py`.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    Boolean,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base
from app.dine_in.codes import LENGTH as CODE_LENGTH


class RestaurantTable(Base):
    """One table, in one restaurant."""

    __tablename__ = "restaurant_tables"

    __table_args__ = (
        # What a scan resolves against, and the reason the column exists.
        UniqueConstraint("restaurant_id", "code", name="uq_table_restaurant_code"),
        # ⚠️ **THE LABEL IS UNIQUE TOO, WHICH IS A PRODUCT DECISION.** A kitchen
        # with two tables both called "7" has a ticket nobody can deliver: a
        # waiter reading "Table 7" off the board must find exactly one table.
        # Refusing the duplicate at the database is cheaper than a plate going
        # to the wrong room.
        UniqueConstraint("restaurant_id", "label", name="uq_table_restaurant_label"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    #: `TBL` + five unambiguous characters. Minted by
    #: `app/dine_in/codes.unique_code`, never typed by a person — an owner names
    #: the table, and the code is ours.
    code: Mapped[str] = mapped_column(String(CODE_LENGTH))

    #: What the restaurant calls it: "7", "Patio 2", "Window". Shown on the
    #: kitchen ticket, so it is the staff's vocabulary and not ours.
    label: Mapped[str] = mapped_column(String(40))

    #: ⚠️ **DEACTIVATED RATHER THAN DELETED IS THE INTENDED PATH.** A table that
    #: is out for repair, or merged into another for the evening, must stop
    #: taking scans without destroying the orders that reference it. Deleting a
    #: table whose sitting is open is what §190 has to guard; marking it
    #: inactive is what an owner actually wants on a Tuesday.
    #:
    #: A scan of an inactive table's code falls through to the ordinary
    #: greeting, exactly as an unknown code does.
    active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=text("true"), nullable=False
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )


class TableSitting(Base):
    """One group's visit to one table: opened by a scan, closed by staff.

    ⚠️ **NAMED A SITTING RATHER THAN A SESSION, BECAUSE `DinerSession` EXISTS AND
    MEANS SOMETHING ELSE.** That row is one diner's conversation state with one
    restaurant — stage, pending flow, the checkout token. This is a group of
    people at a piece of furniture. Two rows called "session" in the same schema
    would be two rows nobody can keep straight.

    The sitting, not the table, is what a cart and a round belong to: a table is
    permanent and its code is printed, while the bill has to start fresh for the
    next group. See `app/cart/service.py` for how one cart attaches here.
    """

    __tablename__ = "table_sittings"

    __table_args__ = (
        # ⚠️ **THE RACE GUARD, AND THE SAME ONE THE CART ALREADY USES.** Two
        # diners scanning one sticker within milliseconds both find no open
        # sitting and both insert; application-level "find or open" cannot be
        # made safe against that, and this can. `uq_active_cart_per_diner` is
        # the precedent, down to the partial predicate.
        Index(
            "uq_open_sitting_per_table",
            "table_id",
            unique=True,
            postgresql_where=text("closed_at IS NULL"),
            sqlite_where=text("closed_at IS NULL"),
        ),
        # What the console's "which tables are occupied" read walks.
        Index("ix_table_sittings_restaurant_closed", "restaurant_id", "closed_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )
    table_id: Mapped[int] = mapped_column(
        ForeignKey("restaurant_tables.id", ondelete="CASCADE"), index=True
    )

    opened_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    #: NULL while the group is still here. ⚠️ **THE WHOLE STATE MACHINE IS THIS
    #: ONE NULL** — it is what `uq_open_sitting_per_table` keys on, what a scan
    #: looks for, and what `CartService` reads to decide whether a diner is
    #: seated at all. A separate boolean would be a second answer to the same
    #: question, and the two would disagree.
    closed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: Who closed it. SET NULL rather than CASCADE: a staff member leaving the
    #: restaurant must not delete the record that a table was closed.
    closed_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )

    #: The `tk…` gateway id minted when staff hit Settle (§205). NULL until then.
    #:
    #: ⚠️ **STORED RATHER THAN DECODED BACK OUT OF ITSELF.** `tk<id>-…` encodes
    #: the sitting, so the webhook could read it off the string — and a forged
    #: `tk7-2610-deadbeef` would then settle table 7 for nothing. Matching the id
    #: we minted is what makes an incoming verdict provably ours.
    #: `orders.payment_txnid` holds its `dk…` for the same reason.
    settlement_txnid: Mapped[str | None] = mapped_column(String(64))

    #: When the money actually arrived. NULL while a bill is outstanding.
    settled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: What the table was billed, in paise, frozen at the moment of billing.
    #:
    #: ⚠️ **THIS DOES NOT MAKE `sittings.tab()` REDUNDANT, AND THE TWO ANSWER
    #: DIFFERENT QUESTIONS.** The tab is "what does this table owe right now",
    #: which must follow the rounds and self-heal when one is cancelled — the
    #: argument the missing `fee_charged_order_id` above is made of. This is
    #: "what did we actually ask them for", which is a receipt and has to keep
    #: saying so even if a round is voided afterwards. `Order.tax_included` is
    #: frozen beside the money it describes on the same reasoning.
    settled_paise: Mapped[int | None] = mapped_column(Integer)

    #: ⚠️ **THERE IS NO `fee_charged_order_id` COLUMN, AND THAT WAS A DECISION
    #: TAKEN AFTER WRITING ONE.** The platform fee is charged once per sitting
    #: (§190), so the obvious shape is a marker stamped by `place_order`. It was
    #: rejected because the marker has to be CLEARED on every path that undoes
    #: the round it was charged on — a staff cancellation, the SLA sweeper's
    #: unpaid expiry, and a refund — and each of those is a separate writer that
    #: would have to remember. One that forgot would let a table eat for free.
    #:
    #: `CartService.calculate_totals` therefore DERIVES it: has any order on this
    #: sitting that is not cancelled already carried a fee? That question
    #: self-heals when a round is cancelled, needs no writer, and cannot drift
    #: from the orders it is a statement about.

    #: ⚠️ **EAGERLY LOADED, BECAUSE THE CONSOLE BOARD READS THROUGH IT.**
    #: `OrderOut.table_label` walks `Order -> TableSitting -> RestaurantTable`
    #: to render one badge, and a lazy load on the way out of an async route is
    #: a `MissingGreenlet` at serialisation time — far from the code that caused
    #: it, which is the failure `Cart.items` already documents.
    table: Mapped["RestaurantTable"] = relationship(lazy="selectin")

    @property
    def open(self) -> bool:
        return self.closed_at is None


class TableSittingMember(Base):
    """One phone at one sitting.

    ⚠️ **A ROW RATHER THAN A COLUMN ON `DinerSession`, AND THE DIFFERENCE IS WHAT
    EACH ROW IS FOR.** `DinerSession` is documented as conversation memory, kept
    deliberately apart from cart state so that "a stale session row can never be
    mistaken for a stale cart". Which table somebody is sitting at is neither
    conversation scratch nor cart state — it is a durable fact about a group of
    people, and it has to be readable in both directions: "where is this diner"
    on every inbound message, and "who is at table 7" for the kitchen ticket.

    The row SURVIVES the sitting closing. It is the only record of who was at a
    table, which a receipt reprinted next week still needs.
    """

    __tablename__ = "table_sitting_members"

    __table_args__ = (
        # Joining twice is the same person sitting down, not a second diner —
        # and a second scan of the same sticker is the common way it happens.
        UniqueConstraint("sitting_id", "diner_wa_id", name="uq_sitting_member"),
        # ⚠️ **WHAT THE HOTTEST READ IN DINE-IN USES.** `CartService` asks
        # "is this diner seated" on every single message, so the lookup is by
        # `(restaurant_id, diner_wa_id)` and joins to the sitting only to check
        # that it is still open.
        Index("ix_sitting_members_restaurant_diner", "restaurant_id", "diner_wa_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    sitting_id: Mapped[int] = mapped_column(
        ForeignKey("table_sittings.id", ondelete="CASCADE"), index=True
    )

    #: ⚠️ **DENORMALISED, FOR `MenuItem.restaurant_id`'S REASON** — "so tenant
    #: scoping never has to join through categories". The seating lookup runs on
    #: every inbound message, and reaching the restaurant through
    #: `table_sittings` would put a join on the hottest path in the feature.
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    diner_wa_id: Mapped[str] = mapped_column(String(32))

    #: What to call them on a ticket: the WhatsApp profile name, captured when
    #: they sat down.
    #:
    #: ⚠️ **NOTHING ELSE IN THIS SCHEMA STORES A DINER'S NAME, WHICH IS WHY THIS
    #: COLUMN EXISTS AND IS NOT A JOIN.** `diners` has no name column at all,
    #: and `app/channels/routing.py` yields the inbound `contacts` array that
    #: carries one straight into a discarded variable. A shared table is the
    #: first surface that needs it: "Biryani ×1" on a six-person ticket tells a
    #: waiter nothing about which chair it goes to.
    #:
    #: ⚠️ **AND IT IS CAPTURED, NOT LOOKED UP LATER.** A profile name is whatever
    #: the diner has set it to today; the ticket has to say what it said when
    #: they ordered. Nullable because a diner can have no profile name, and
    #: `label_for` falls back to the last four digits of their number rather
    #: than printing nothing.
    display_name: Mapped[str | None] = mapped_column(String(120))

    #: When they sat down. Not decoration: a diner who joins a round late is
    #: visible, and "who was here when this round was placed" is answerable.
    joined_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
