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
    CheckConstraint,
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, JSONColumn


class CartStatus(str, enum.Enum):
    active = "active"
    ordered = "ordered"
    abandoned = "abandoned"


def _now() -> datetime:
    return datetime.now(UTC)


class Cart(Base):
    __tablename__ = "carts"
    __table_args__ = (
        # The race guard. Application-level "find or create" cannot be made safe
        # against concurrent webhook deliveries; this can.
        Index(
            "uq_active_cart_per_diner",
            "restaurant_id",
            "diner_wa_id",
            unique=True,
            postgresql_where=text("status = 'active'"),
            sqlite_where=text("status = 'active'"),
        ),
        Index("ix_carts_restaurant_diner", "restaurant_id", "diner_wa_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )
    # The WhatsApp id, same value `Order.diner_wa_id` stores.
    diner_wa_id: Mapped[str] = mapped_column(String(32))

    status: Mapped[CartStatus] = mapped_column(
        Enum(CartStatus, name="cart_status", native_enum=False),
        default=CartStatus.active,
        index=True,
    )
    # Stored per cart rather than assumed: the totals shown to a diner must be
    # reproducible later, and "it was always INR" is an assumption, not a record.
    currency: Mapped[str] = mapped_column(String(3), default="INR")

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
        UniqueConstraint(
            "cart_id", "menu_item_id", "variant_key", name="uq_cart_line"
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
    menu_item_id: Mapped[int] = mapped_column(
        ForeignKey("menu_items.id", ondelete="RESTRICT"), index=True
    )

    quantity: Mapped[int] = mapped_column(Integer, default=1)
    unit_price_paise: Mapped[int] = mapped_column(BigInteger)

    # Canonical form of `customizations`, e.g. "spice=hot". Empty string for a
    # plain line — NULL would make the unique constraint stop working, since
    # NULL is not equal to NULL in either dialect.
    variant_key: Mapped[str] = mapped_column(String(200), default="")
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
        return self.unit_price_paise * self.quantity
