"""Menu categories and items.

Seeded from `menu.json`, then owned by the console. Prices are integer paise.
"""

from datetime import UTC, datetime

from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    ForeignKey,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base, JSONColumn


class MenuCategory(Base):
    __tablename__ = "menu_categories"
    # The seed looks categories up by (restaurant_id, slug) to stay idempotent;
    # without this constraint a duplicate would make that lookup raise.
    __table_args__ = (
        UniqueConstraint("restaurant_id", "slug", name="uq_category_restaurant_slug"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )
    slug: Mapped[str] = mapped_column(String(64))
    title: Mapped[str] = mapped_column(String(80))
    sort_order: Mapped[int] = mapped_column(Integer, default=0)

    restaurant: Mapped["Restaurant"] = relationship(  # noqa: F821
        back_populates="categories"
    )
    items: Mapped[list["MenuItem"]] = relationship(
        back_populates="category",
        cascade="all, delete-orphan",
        order_by="MenuItem.sort_order",
    )


class MenuItem(Base):
    __tablename__ = "menu_items"
    __table_args__ = (
        UniqueConstraint("restaurant_id", "slug", name="uq_item_restaurant_slug"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    category_id: Mapped[int] = mapped_column(
        ForeignKey("menu_categories.id", ondelete="CASCADE"), index=True
    )
    # Denormalised so tenant scoping never has to join through categories.
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    slug: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(120))
    price_paise: Mapped[int] = mapped_column(BigInteger)
    description: Mapped[str | None] = mapped_column(Text)
    veg: Mapped[bool] = mapped_column(Boolean, default=True)
    spice: Mapped[str | None] = mapped_column(String(16))
    popular: Mapped[bool] = mapped_column(Boolean, default=False)
    available: Mapped[bool] = mapped_column(Boolean, default=True)
    customizable: Mapped[list[str]] = mapped_column(JSONColumn, default=list)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)

    # Photo. `image_blob` is the object name inside the container, kept so a
    # replace or delete can remove the old blob instead of orphaning it — the
    # URL alone would work but parsing it back into a name is fragile.
    image_url: Mapped[str | None] = mapped_column(String(500))
    image_blob: Mapped[str | None] = mapped_column(String(200))

    # Nutrition, per serving. All nullable on purpose: most kitchens have no lab
    # numbers, and a 0 would read as "zero calories" rather than "unknown".
    # Numeric, not float — one decimal, exactly. (Money stays integer paise;
    # this is a different quantity and doesn't bend that rule.)
    calories: Mapped[int | None] = mapped_column(Integer)
    protein_g: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    carbs_g: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))
    fat_g: Mapped[Decimal | None] = mapped_column(Numeric(5, 1))

    ingredients: Mapped[list[str]] = mapped_column(JSONColumn, default=list)

    # Descriptive labels (spicy, tangy, crispy…). Distinct from `spice` above,
    # which is an ordered level the WhatsApp agent drives its spice picker from.
    # An item can be spice="hot" and tagged "tangy".
    tags: Mapped[list[str]] = mapped_column(JSONColumn, default=list)

    #: The HSN code for this dish, when it is genuinely a good.
    #:
    #: ⚠️ THE EXCEPTION, NOT THE RULE, AND ALMOST ALWAYS NULL. A restaurant meal
    #: is a SERVICE — one SAC (996331) covers the whole supply, and putting a
    #: goods code on a plate of biryani is wrong rather than merely unnecessary.
    #: HSN belongs to things sold as they were bought: a sealed bottle of water,
    #: a packaged snack off the counter. Null falls back to the restaurant's
    #: `sac_code`, which is what an invoice line prints.
    hsn_code: Mapped[str | None] = mapped_column(String(8))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    # Added for catalog sync: `created_at` alone gives no way to find dishes
    # edited since the last push, so every pass would have to hash the entire
    # menu. Meta allows 100 catalog batch calls per hour, which is generous per
    # call and unforgiving if the work is done per item.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    category: Mapped["MenuCategory"] = relationship(back_populates="items")

    # The questions this dish asks a diner. Cascaded, because a group belongs to
    # its dish and nothing else — deleting the dish must not strand priced
    # options that no menu can reach.
    #
    # Ordered here so every reader — the console, the Flow, the button fallback
    # — shows the same questions in the same order without sorting again.
    option_groups: Mapped[list["MenuOptionGroup"]] = relationship(  # noqa: F821
        cascade="all, delete-orphan",
        order_by="MenuOptionGroup.sort_order, MenuOptionGroup.id",
    )
