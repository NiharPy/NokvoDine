"""How a dish varies, and what the variation costs.

WHAT THIS REPLACES. `MenuItem.customizable` is a `list[str]`, and in the whole
history of this codebase the only member anyone has ever put in it is the
literal `"spice"` — checked by five expressions of the form
`"spice" in (item.customizable or [])`. There is no option list, no price, no
required flag and no cardinality, and the three spice levels are hardcoded in
four separate places in two different value sets.

So a real menu could not be described. A Peri Peri Chicken Burrito with a
choice of sauce, optional extra fillings at +₹40, and a spice level was one row
with a flag: the sauces did not exist, the kitchen never learned them, and the
bill could not charge for them.

⚠️ **THE PRICE LIVES HERE, IN A COLUMN, AND NOWHERE ELSE.** This is the first
feature in the system that can change what a line costs, and
`app/models/cart.py` states the rule it has to survive: `unit_price_paise` is
"always written from `menu_items.price_paise` and never from a caller, which is
why no command object in `app.cart.commands` carries a price field at all: an
invented price is unrepresentable rather than merely rejected."

That property is preserved exactly. A diner's client sends option **ids**;
`app/cart/options.py:price_options` loads these rows and computes the money.
Nothing over the wire carries an amount, so an invented add-on price stays
unrepresentable rather than merely rejected — which README §5 records as a
compliance commitment in the App Review submission, not a preference.

TWO TABLES RATHER THAN JSON ON `customizable`. The column is already JSON and a
nested blob would have needed no migration, which is exactly the temptation. It
was refused because an option needs a stable id to be priced by and audited
against, and a price belongs in a queryable column — "which dishes have an
add-on over ₹100" should be a query, not a scan of a blob.

TENANT-SCOPED TWICE OVER. Both tables carry `restaurant_id` even though it is
reachable by joining through `menu_items`, for the same reason
`MenuItem.restaurant_id` is denormalised: tenant scoping should never need a
join, because a scoping clause that is easy to write is a scoping clause that
gets written.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base

#: How many groups one dish may carry. Six is more than any real menu asks for,
#: and it is also a WhatsApp payload cap: every group travels in the Flow send
#: payload as its own slot, and the Flow screen declares a fixed number of them
#: because Flow JSON has no repeater (`app/chat/flow.py`).
MAX_GROUPS = 6

#: How many options one group may carry. Ten is the row budget of a WhatsApp
#: list, which is the fallback surface when a Flow cannot be sent.
MAX_OPTIONS = 10


def _now() -> datetime:
    return datetime.now(UTC)


class MenuOptionGroup(Base):
    """One question asked about a dish. "Sauces", "Size", "Spice level"."""

    __tablename__ = "menu_option_groups"
    __table_args__ = (
        Index("ix_menu_option_groups_item", "menu_item_id", "sort_order"),
        # `min <= max` is the only relationship between them that means
        # anything. Enforced here rather than in the schema layer because a
        # group that cannot be satisfied would block its dish from ever being
        # ordered, and that is worth making unrepresentable.
        CheckConstraint(
            "min_select >= 0 AND max_select >= 1 AND min_select <= max_select",
            name="ck_option_group_bounds",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )
    menu_item_id: Mapped[int] = mapped_column(
        ForeignKey("menu_items.id", ondelete="CASCADE"), index=True
    )

    title: Mapped[str] = mapped_column(String(80))

    #: THE TWO NUMBERS THAT SAY EVERYTHING ABOUT A GROUP.
    #:
    #:   min=1, max=1   a required single choice   ("Size")
    #:   min=0, max=1   an optional single choice  ("Sauce, if you want one")
    #:   min=0, max=n   optional extras            ("Extra fillings")
    #:   min=2, max=3   "pick two or three"
    #:
    #: `min_select >= 1` IS what "required" means — there is no separate flag,
    #: because two fields that must agree are a bug factory. A dish with any
    #: such group is not added to a cart until the group is answered
    #: (`app/cart/options.py:needs_customization`).
    min_select: Mapped[int] = mapped_column(Integer, default=0)
    max_select: Mapped[int] = mapped_column(Integer, default=1)

    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )

    options: Mapped[list["MenuOption"]] = relationship(
        back_populates="group",
        cascade="all, delete-orphan",
        order_by="MenuOption.sort_order, MenuOption.id",
    )

    @property
    def required(self) -> bool:
        return self.min_select >= 1

    @property
    def single(self) -> bool:
        """Whether this renders as a radio rather than a checkbox.

        Read by `app/chat/customize.py`, which declares one slot pool per kind
        because a Flow component is one or the other and binding a cardinality
        to dynamic data is unproven.
        """
        return self.max_select <= 1


class MenuOption(Base):
    """One answer to a group's question, and what choosing it costs."""

    __tablename__ = "menu_options"
    __table_args__ = (
        Index("ix_menu_options_group", "group_id", "sort_order"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )
    group_id: Mapped[int] = mapped_column(
        ForeignKey("menu_option_groups.id", ondelete="CASCADE"), index=True
    )

    name: Mapped[str] = mapped_column(String(80))

    #: What choosing this adds to the line, in paise. Integer, like every other
    #: amount in this system (README §5). Zero is the common case — a spice
    #: level costs nothing.
    #:
    #: SIGNED, DELIBERATELY. "Small, −₹30" is a real menu line, and modelling
    #: discounts as a separate concept would mean two ways to change a price.
    #: `app/cart/options.py` is responsible for the consequence: a line's total
    #: is floored at zero, because `ck_cart_item_price_nonneg` exists and
    #: because nobody is paid to eat.
    price_delta_paise: Mapped[int] = mapped_column(BigInteger, default=0)

    #: Sold out today. Kept rather than deleted so a cart line that already
    #: chose it still renders, exactly as `MenuItem.available` works.
    available: Mapped[bool] = mapped_column(Boolean, default=True)

    #: Pre-ticked when the flow opens, and what "add as is" applies. Only
    #: meaningful on a group the diner may skip; a required group's default is
    #: a convenience, never a substitute for asking.
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)

    sort_order: Mapped[int] = mapped_column(Integer, default=0)

    group: Mapped["MenuOptionGroup"] = relationship(back_populates="options")
