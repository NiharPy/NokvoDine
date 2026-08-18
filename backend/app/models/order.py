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
    ForeignKey,
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


class OrderStatus(str, enum.Enum):
    new = "new"
    completed = "completed"
    cancelled = "cancelled"


class Order(Base):
    __tablename__ = "orders"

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
    delivery_paise: Mapped[int] = mapped_column(BigInteger)
    total_paise: Mapped[int] = mapped_column(BigInteger)

    # Lets seeded rows be cleared with one DELETE once real orders arrive.
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False, index=True)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC), index=True
    )
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    items: Mapped[list["OrderItem"]] = relationship(
        back_populates="order", cascade="all, delete-orphan"
    )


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
    spice: Mapped[str | None] = mapped_column(String(16))

    order: Mapped["Order"] = relationship(back_populates="items")

    @property
    def line_total_paise(self) -> int:
        return self.price_paise * self.qty
