"""Carts — the in-progress order, before it becomes an `Order`.

Until now the cart lived in a module-level `SESSIONS` dict in the WhatsApp demo
agent. That has two failure modes that are invisible in a single-process demo
and fatal in production: a restart drops every in-progress cart silently, and a
second replica cannot see the first one's carts, so a diner's next message lands
on an empty cart depending on which container answers.

Design notes that are load-bearing:

**One active cart per diner per restaurant**, enforced by a partial unique
index rather than by application code. Two concurrent webhook deliveries can
both find "no active cart" and both insert; only a database constraint closes
that race. Non-active carts are exempt so history survives checkout.

**`unit_price_paise` is a snapshot**, following `OrderItem`'s precedent — a menu
price change mid-conversation must not silently rewrite the total the diner was
already shown. It is always written from `menu_items.price_paise` and never from
a caller, which is why no command object in `app.cart.commands` carries a price
field at all: an invented price is unrepresentable rather than merely rejected.

**`variant_key` makes a line unique**, not `menu_item_id` alone. "Paneer Tikka
mild" and "Paneer Tikka hot" are two lines, which is what the demo's
`(item_id, spice)` dedupe already did. Storing a canonical string rather than
hashing the JSON keeps the uniqueness constraint expressible on both Postgres
and SQLite, and keeps it readable in a psql session.

All money is integer paise (README §5). No floats anywhere in this module.
"""

import enum
from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    false,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, JSONColumn
from app.models.menu_option import MAX_GROUPS, MAX_OPTIONS
from app.models.order import FulfilmentMode


class CartStatus(str, enum.Enum):
    active = "active"
    ordered = "ordered"
    abandoned = "abandoned"


#: Widest `variant_key` a legal selection can produce, with headroom.
#:
#: `MAX_GROUPS` groups, each `<group id>=<up to MAX_OPTIONS ids joined by +>`,
#: joined by `;`. Computed from the caps rather than typed, so raising either
#: cap cannot leave a column that silently truncates.
_ID_WIDTH = 9  # a Postgres `serial` at its ceiling
MAX_VARIANT_KEY = (
    (_ID_WIDTH + 1 + MAX_OPTIONS * _ID_WIDTH + (MAX_OPTIONS - 1)) * MAX_GROUPS
    + (MAX_GROUPS - 1)
)


def _now() -> datetime:
    return datetime.now(UTC)


class Cart(Base):
    __tablename__ = "carts"
    __table_args__ = (
        # The race guard. Application-level "find or create" cannot be made safe
        # against concurrent webhook deliveries; this can.
        #
        # ⚠️ **NARROWED BY §190 TO PERSONAL CARTS ONLY.** A dine-in cart belongs
        # to a SITTING and is shared by everyone at the table, so it has no one
        # diner to be unique per — it carries the `''` sentinel in
        # `diner_wa_id` and its own index below. Without the added predicate,
        # every dine-in cart in a restaurant would collide on
        # `(restaurant_id, '')` and the second table to seat anybody would fail.
        Index(
            "uq_active_cart_per_diner",
            "restaurant_id",
            "diner_wa_id",
            unique=True,
            postgresql_where=text(
                "status = 'active' AND table_sitting_id IS NULL"
            ),
            sqlite_where=text("status = 'active' AND table_sitting_id IS NULL"),
        ),
        # The dine-in counterpart: one active cart per open sitting, so the
        # table's round is a single row no matter how many phones are adding to
        # it. Same mechanism, same reason — two diners tapping "add" at once
        # cannot be serialised in application code.
        Index(
            "uq_active_cart_per_sitting",
            "table_sitting_id",
            unique=True,
            postgresql_where=text(
                "status = 'active' AND table_sitting_id IS NOT NULL"
            ),
            sqlite_where=text(
                "status = 'active' AND table_sitting_id IS NOT NULL"
            ),
        ),
        Index("ix_carts_restaurant_diner", "restaurant_id", "diner_wa_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )
    #: The WhatsApp id, same value `Order.diner_wa_id` stores — and `''` on a
    #: dine-in cart, which belongs to a table rather than to a person.
    #:
    #: ⚠️ **THE EMPTY STRING, NOT NULL, AND `variant_key` ONE CLASS DOWN IS THE
    #: PRECEDENT.** A shared cart has no single diner, and the obvious fix is to
    #: make this nullable. The sentinel is better for two reasons: it keeps a
    #: load-bearing column NOT NULL so no reader has to become three-valued, and
    #: `app/diagnose.py` already does `cart.diner_wa_id[-4:]` — which is `''` on
    #: a sentinel and a `TypeError` on a null, in a diagnostic script nobody
    #: runs until something is already wrong.
    #:
    #: ⚠️ **AND IT IS NEVER THE KEY FOR A DINE-IN CART.** `table_sitting_id`
    #: below is. The two columns are mutually exclusive per row — a personal
    #: cart has a diner and no sitting, a table's cart has a sitting and no
    #: diner — and `app/cart/service.py` is the only writer of either.
    diner_wa_id: Mapped[str] = mapped_column(String(32))

    #: The sitting this cart belongs to, on a dine-in cart (§190). NULL on every
    #: personal cart, which is every cart placed before §190.
    #:
    #: This is what makes one cart shared: every diner seated at the sitting
    #: resolves to this row, and each line records who added it. See
    #: `CartService.get_cart`.
    table_sitting_id: Mapped[int | None] = mapped_column(
        ForeignKey("table_sittings.id", ondelete="CASCADE"), index=True
    )

    status: Mapped[CartStatus] = mapped_column(
        Enum(CartStatus, name="cart_status", native_enum=False),
        default=CartStatus.active,
        index=True,
    )
    # Stored per cart rather than assumed: the totals shown to a diner must be
    # reproducible later, and "it was always INR" is an assumption, not a record.
    currency: Mapped[str] = mapped_column(String(3), default="INR")

    #: Delivery or takeaway. On the CART and not only on the order, because the
    #: bill depends on it before an order exists: `calculate_totals` zeroes the
    #: delivery line and clears the per-kilometre rate from this, and every cart
    #: screen the diner sees is rendered from that.
    #:
    #: Answered once per order, before the address is asked for, and it is what
    #: decides whether the address is asked for at all.
    fulfilment_mode: Mapped[FulfilmentMode] = mapped_column(
        Enum(FulfilmentMode, name="fulfilment_mode", native_enum=False),
        default=FulfilmentMode.delivery,
        server_default=text("'delivery'"),
    )

    #: Whether the mode above is the DINER'S ANSWER or merely the default.
    #:
    #: ⚠️ **A SEPARATE COLUMN BECAUSE `fulfilment_mode` CANNOT CARRY THIS.** It
    #: is NOT NULL with a server default of `delivery` — deliberately, so that
    #: no branch has to interpret a null — which means `delivery` on a cart is
    #: two different facts: "the diner chose delivery" and "nobody has said".
    #: The greeting now asks, so something has to tell the cart screen whether
    #: the question is still open; without this it would ask a second time
    #: exactly the diner who has already answered.
    #:
    #: ⚠️ AND IT LIVES ON THE CART, NOT THE SESSION, for the reason
    #: `app/models/messaging.py` states: the cart tables are authoritative for
    #: the cart. That also makes the lifetime right for free — a placed,
    #: abandoned or cleared cart is replaced by a fresh one, and the next order
    #: is asked again rather than inheriting an answer about the last one.
    fulfilment_chosen: Mapped[bool] = mapped_column(
        Boolean, default=False, server_default=false(), nullable=False
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    items: Mapped[list["CartItem"]] = relationship(
        back_populates="cart",
        cascade="all, delete-orphan",
        order_by="CartItem.id",
        lazy="selectin",
    )


class CartItem(Base):
    __tablename__ = "cart_items"
    __table_args__ = (
        # ⚠️ **`added_by_wa_id` JOINED THIS IN §190, AND IT IS WHAT MAKES A
        # SHARED CART POSSIBLE.** Two friends at one table ordering the same
        # dish with the same options are two lines, each attributed — without
        # the fourth column they would merge into one line credited to whoever
        # was first, and the plate would reach the wrong person.
        UniqueConstraint(
            "cart_id",
            "menu_item_id",
            "variant_key",
            "added_by_wa_id",
            name="uq_cart_line",
        ),
        # quantity 0 is not "removed", it is a bug. Removal deletes the row, so
        # a zero here would render as a free line on the diner's bill.
        CheckConstraint("quantity >= 1", name="ck_cart_item_quantity_positive"),
        CheckConstraint("unit_price_paise >= 0", name="ck_cart_item_price_nonneg"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    cart_id: Mapped[int] = mapped_column(
        ForeignKey("carts.id", ondelete="CASCADE"), index=True
    )
    # RESTRICT, not SET NULL: unlike `OrderItem` this is live state, not history.
    # A cart line pointing at a deleted menu item cannot be priced or ordered,
    # so the delete should fail loudly rather than leave an unfulfillable line.
    #: ⚠️ CASCADE, AND IT USED TO BE `RESTRICT` — WHICH MADE A DISH
    #: UNDELETABLE THE MOMENT ANY DINER PUT IT IN A CART. That is a daily
    #: operation for a restaurant, and it failed as a 500 with a foreign-key
    #: violation, so nothing on the console said what was wrong. It also made a
    #: restaurant undeletable, because deleting one cascades to its menu.
    #:
    #: ⚠️ THE ASYMMETRY WITH `order_items` IS THE POINT, NOT AN INCONSISTENCY.
    #: There the rule is SET NULL, because an order is a HISTORICAL BILL: the
    #: line carries its own snapshotted name and price and must survive the dish
    #: being withdrawn (`app/models/order.py:344`). A cart is the opposite —
    #: live working state, no historical value, and a line pointing at a dish
    #: that no longer exists can never be checked out. Keeping it would preserve
    #: nothing and block everything.
    #:
    #: SET NULL is not even available here: the column is non-nullable and
    #: `uq_cart_line` includes this column, so a null would break the
    #: uniqueness that stops one dish appearing twice in a cart.
    menu_item_id: Mapped[int] = mapped_column(
        ForeignKey("menu_items.id", ondelete="CASCADE"), index=True
    )

    #: Who put this line in the cart (§190).
    #:
    #: ⚠️ **NOT NULL, WITH `''` FOR "THE CART'S OWN DINER" — AND NULL HERE WOULD
    #: BE A SILENT REGRESSION ON EVERY DELIVERY ORDER.** This column is part of
    #: `uq_cart_line`, and Postgres treats NULLs as DISTINCT in a unique index.
    #: A nullable column would therefore stop that constraint deduplicating
    #: personal carts at all: `add_item` leans on the IntegrityError to find the
    #: line it should increment, so instead of "biryani ×2" a diner would get
    #: two rows of "biryani ×1", with nothing raised anywhere.
    #:
    #: `variant_key` made the same choice for the same reason, which is why the
    #: sentinel is `''` rather than anything more expressive.
    #:
    #: On a personal cart this is the cart's one diner; on a dine-in cart it is
    #: whichever phone added the line, and it is what the kitchen ticket prints
    #: so the plate reaches the right person at a table of six.
    added_by_wa_id: Mapped[str] = mapped_column(
        String(32), default="", server_default=text("''"), nullable=False
    )

    quantity: Mapped[int] = mapped_column(Integer, default=1)
    unit_price_paise: Mapped[int] = mapped_column(BigInteger)

    # What the chosen options add to this line, per unit, in paise.
    #
    # A SEPARATE COLUMN RATHER THAN FOLDED INTO `unit_price_paise`, so that the
    # sentence in this module's docstring stays literally true: the unit price
    # is always the menu price and never anything else. It also keeps the
    # add-on total auditable — "what did the extras cost" is a column, not a
    # subtraction — and it is what `line_total_paise` adds in.
    #
    # Written only by `app/cart/options.py:price_options`, from
    # `menu_options.price_delta_paise`. No caller supplies it, for the same
    # reason no caller supplies `unit_price_paise`.
    options_paise: Mapped[int] = mapped_column(BigInteger, default=0)

    # The chosen options, frozen for display:
    #   [{"group": "Sauces", "name": "Peri peri", "price_paise": 4000}, …]
    #
    # A snapshot, like `unit_price_paise` — renaming an option next month must
    # not rewrite what a diner is looking at in their cart right now. Read by
    # the console and the kitchen; never queried by.
    options: Mapped[list] = mapped_column(JSONColumn, default=list)

    # Canonical form of `customizations`, e.g. "spice=hot". Empty string for a
    # plain line — NULL would make the unique constraint stop working, since
    # NULL is not equal to NULL in either dialect.
    #
    # WIDENED FROM 200 when options arrived, and the number is derived rather
    # than picked. A dish may carry `MAX_GROUPS` (6) groups of up to
    # `MAX_OPTIONS` (10) options; a multi-select group's value is a `+`-joined
    # list of ids, so one group costs `id + '=' + 10 ids + 9 joins` and the
    # whole key costs six of those plus five `;`. At nine-digit ids — what a
    # Postgres `serial` reaches — that is 659 characters. 400 was the first
    # guess and `tests/cart/test_options.py` refused it.
    #
    # Overflowing would not raise: `String` truncates, and two different orders
    # would silently fold into one cart line. So the headroom is deliberate.
    variant_key: Mapped[str] = mapped_column(String(MAX_VARIANT_KEY), default="")
    customizations: Mapped[dict] = mapped_column(JSONColumn, default=dict)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    cart: Mapped["Cart"] = relationship(back_populates="items")

    @property
    def line_total_paise(self) -> int:
        """What this line costs, options included.

        The one place the two price columns are combined. Everything that shows
        a diner a number — `calculate_totals`, the cart renderer, the Flow's
        line labels — goes through here, so an add-on cannot be charged in one
        view and forgotten in another.
        """
        return (self.unit_price_paise + self.options_paise) * self.quantity
