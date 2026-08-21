"""What we believe is in each restaurant's Meta catalog.

NOT a copy of the menu. `menu_items` is the desired state; this is the
*believed actual* state of a system we do not own. Sync is the diff between
them, and holding both is what makes that possible:

    desired  = menu_items, minus those that cannot be products
    actual   = catalog_products
    create   = desired \\ actual
    update   = in both, content_hash differs
    delete   = actual \\ desired

DELETES ARE THE REASON THIS TABLE EXISTS.

Creates and updates could be driven incrementally off a timestamp on
`menu_items`. Deletes cannot: when a dish is removed from the menu its row is
gone, and nothing left in the database knows a product for it was ever pushed.
Without this table a deleted dish stays in the catalog indefinitely — which is
a kitchen being asked for food it no longer makes, at a price nobody set.

`content_hash` is what keeps the sync cheap. Meta allows 100 catalog batch
calls per hour, and a restaurant editing one dish must not cause every other
dish to be re-pushed.
"""

import enum
from datetime import UTC, datetime

from sqlalchemy import (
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

from app.core.db import Base


class ProductState(str, enum.Enum):
    """Where one dish stands with respect to the catalog.

    `excluded_no_image` is a first-class state rather than an absent row, and
    that is deliberate: the console has to be able to tell a restaurant WHICH
    dishes are missing from its catalog and why. An absent row cannot say
    anything, and "your catalog is incomplete" without a list is not actionable.

    `rejected` is Meta's verdict, not ours — items added to a connected catalog
    are automatically reviewed and can be refused. We cannot predict the
    reasons, so the reason text is stored verbatim in `error`.
    """

    pending = "pending"
    synced = "synced"
    excluded_no_image = "excluded_no_image"
    rejected = "rejected"
    failed = "failed"


# States in which we believe a product is actually live in the catalog. Used to
# decide whether a catalog message is worth sending at all.
PRESENT = (ProductState.synced,)


def _now() -> datetime:
    return datetime.now(UTC)


class CatalogProduct(Base):
    __tablename__ = "catalog_products"
    __table_args__ = (
        # The retailer id is unique per restaurant, not globally: two
        # restaurants may both sell a `chicken_biryani`, and they are different
        # products in different catalogs. Mirrors `uq_item_restaurant_slug`,
        # which is where the value comes from.
        UniqueConstraint(
            "restaurant_id", "retailer_id", name="uq_catalog_product_retailer_id"
        ),
        Index("ix_catalog_products_state", "restaurant_id", "state"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    # `menu_items.slug`. Kept as a plain string rather than an FK on purpose:
    # this row must SURVIVE the menu item being deleted, because that is
    # precisely when it is needed — to know there is a product left in the
    # catalog that has to be removed.
    retailer_id: Mapped[str] = mapped_column(String(100))

    # Nullable, and set to NULL when the dish is deleted. Useful for joining
    # back to the menu while the item still exists, never relied on.
    menu_item_id: Mapped[int | None] = mapped_column(
        ForeignKey("menu_items.id", ondelete="SET NULL")
    )

    state: Mapped[ProductState] = mapped_column(
        Enum(ProductState, name="catalog_product_state", native_enum=False),
        default=ProductState.pending,
    )

    # Digest of the last payload we successfully pushed. NULL until a push has
    # succeeded, so a failed first attempt retries rather than being mistaken
    # for up to date.
    content_hash: Mapped[str | None] = mapped_column(String(64))

    # Meta's rejection reason, or the transport error. Verbatim: these are not
    # values we can enumerate ahead of time.
    error: Mapped[str | None] = mapped_column(Text)

    synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )
