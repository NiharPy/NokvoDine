"""Menu categories and items.

Seeded from `menu.json`, then owned by the console. Prices are integer paise.
"""

from datetime import UTC, datetime

from decimal import Decimal

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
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
        # ⚠️ THE DATABASE REFUSES A NEGATIVE COUNTER, which is what makes the
        # guarded UPDATE in `app/menu/inventory.py` safe to rely on rather than
        # merely likely to work. That statement is written so it cannot
        # oversell; this constraint is what would catch a future caller who
        # decrements some other way. NULL passes — untracked is not negative.
        CheckConstraint(
            "portions_remaining IS NULL OR portions_remaining >= 0",
            name="ck_item_portions_non_negative",
        ),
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

    # ------------------------------------------------------------- portions
    #
    # How many servings of this dish exist right now, and what was prepped to
    # get there. See `app/menu/inventory.py` for the whole mechanism; what
    # matters at the schema level is the meaning of NULL.
    #
    # ⚠️ **NULL MEANS UNTRACKED, AND EVERY ROW THAT EXISTS TODAY IS NULL.** A
    # kitchen that never counts portions must keep selling exactly as it did —
    # the same reasoning as the nullable `opens_at`/`closes_at` of the
    # admission work (README §79): a feature that retroactively closed every
    # restaurant would be a worse outage than the problem it solves. 0 is a
    # different statement from NULL and the two must never be conflated: 0 is
    # "I prepped some and they are gone", NULL is "I do not count this dish".
    portions_remaining: Mapped[int | None] = mapped_column(Integer)
    #: What the last `prep` set the counter to, kept only so the console can say
    #: "12 of 40 left". Not load-bearing: nothing decides anything from it, and
    #: a top-up deliberately does not move it — "12 of 40" after a +10 would be
    #: a lie about either number.
    portions_initial: Mapped[int | None] = mapped_column(Integer)

    #: ⚠️ **WHY THE DISH IS OFF, WHICH IS A DIFFERENT QUESTION FROM WHETHER.**
    #: Non-null means the portion counter turned it off; NULL with
    #: `available=False` means a person did, by hand.
    #:
    #: Without this column the two are indistinguishable, and restoring a
    #: portion — which a cancelled order does — would switch a dish back on
    #: that an owner had deliberately pulled. An owner who marks a bad batch
    #: unavailable, and whose next unpaid order expires, would find it back on
    #: the menu. The counter may only ever undo its own decision.
    sold_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    customizable: Mapped[list[str]] = mapped_column(JSONColumn, default=list)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)

    # Photo. `image_blob` is the object name inside the container, kept so a
    # replace or delete can remove the old blob instead of orphaning it — the
    # URL alone would work but parsing it back into a name is fragile.
    image_url: Mapped[str | None] = mapped_column(String(500))
    image_blob: Mapped[str | None] = mapped_column(String(200))

    #: The same photo, small enough to ride inside a WhatsApp Flow picker (§191).
    #:
    #: ⚠️ **STORED RATHER THAN DERIVED, AND THE REASON IS A 10-SECOND TIMEOUT.**
    #: A Flows endpoint request times out after ten seconds, and the dine-in
    #: menu screen shows a dozen dishes at once — fetching a dozen photographs
    #: from blob storage and re-encoding each one inside that budget is not
    #: something to rely on, and it would happen again on every screen exchange.
    #: `app/core/storage.py:thumbnail_b64` computes it once, at upload.
    #:
    #: ⚠️ **AND IT IS BASE64, BECAUSE META DOES NOT FETCH A URL HERE.** A list
    #: component's `image` property carries the bytes inline, capped at 100KB of
    #: encoded payload. `image_url` above is the opposite arrangement — the Cloud
    #: API fetches that one by URL — so the two cannot be collapsed into one
    #: column however alike they look.
    #:
    #: NULL for every dish with no photo, and for a photo whose thumbnail would
    #: not fit the cap. A menu row without a picture still sells food; a Flow
    #: Meta refuses sells none.
    image_thumb_b64: Mapped[str | None] = mapped_column(Text)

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
