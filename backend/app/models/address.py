"""Where the food goes.

**Until this table existed, no NOKVO order carried a delivery address.** Not a
partial implementation — `orders` held four money columns, the diner's WhatsApp
id and its lines, and nothing about where any of it was going. The kitchen found
out by telephone, or did not. The gap was already visible in the schema next
door: `RejectionReason.cannot_deliver` renders as "they can't deliver to that
address", a rejection reason for something the system never asked for.

TENANT-SCOPED, AND THAT IS A REFUSAL RATHER THAN A DEFAULT. The obvious home for
a person's address is `diners`, which is keyed on `wa_id` alone and is the only
table in this schema with no `restaurant_id`. Its docstring says why that
exception is narrow: "Nothing tenant-owned lands in this table — no order, no
dish, no amount, no restaurant reference. It holds an identity, a consent
decision, and a preference vector."

A home address is none of those. A diner who gave their address to one kitchen
has not given it to every kitchen on the platform, and quietly making it visible
platform-wide would be a privacy decision taken by a schema choice instead of by
a person. So it is scoped like everything else, and cross-restaurant reuse — if
it is ever wanted — has to arrive the way `taste_sharing_consent_at` did, as
something a diner is asked about.

WHAT IS NULLABLE, AND WHY IT MATTERS. Every structured field is. A diner types
their address as a sentence, and until Google Places resolves it there is
nothing to put in `city` or `pincode` that would not be a guess. A guessed
component reads exactly like a known one and is worse than an empty column,
which is the same reasoning `app/menu/importer.py` applies to a price it could
not parse. `raw` always holds what the diner actually wrote, so nothing is lost
by declining to invent the rest.

SOFT DELETE, because an order is the reason this row exists. A diner removing
"Home" must not blank out where last month's order went — but the order does not
depend on this row surviving either, because `orders` snapshots the address at
placement (see `app/models/order.py`). The soft delete protects the picker's
history; the snapshot protects the order. Both, not either.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    DateTime,
    Float,
    ForeignKey,
    Index,
    Integer,
    String,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

#: Longest address line accepted from a diner. Generous — an Indian address with
#: a flat, a building, a lane and a landmark runs long, and truncating the one
#: field a rider actually reads is the wrong economy. Matches
#: `Order.delivery_address_text` exactly, because that column is a copy of this
#: one and a mismatch would silently clip at placement.
MAX_ADDRESS = 300


def _now() -> datetime:
    return datetime.now(UTC)


class DinerAddress(Base):
    """One place one diner has asked one restaurant to deliver to."""

    __tablename__ = "diner_addresses"
    __table_args__ = (
        # Every read is "this diner's addresses at this restaurant, newest
        # first". One composite index answers it; separate indexes would not.
        Index(
            "ix_diner_addresses_lookup",
            "restaurant_id",
            "diner_wa_id",
            "last_used_at",
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )
    # A bare string, joined on rather than an FK to `diners`, exactly as
    # `carts`, `orders`, `diner_sessions` and `processed_messages` already do.
    # See the `Diner` docstring on why four live tables were not backfilled to
    # gain a join that string equality already provides.
    diner_wa_id: Mapped[str] = mapped_column(String(32))

    # ------------------------------------------------------------- the address
    #
    # `raw` is the only field guaranteed to be populated: it is what the diner
    # typed, verbatim, and it is what the kitchen and the rider are shown. The
    # structured fields below are filled only when something authoritative —
    # Google Places — supplied them.
    raw: Mapped[str] = mapped_column(String(MAX_ADDRESS))

    #: What the diner calls this place. Nullable because nothing asks yet; the
    #: picker falls back to a clipped `raw`.
    label: Mapped[str | None] = mapped_column(String(40))

    #: Stable across a re-resolve, so a stale address can be refreshed without
    #: asking the diner again. Null until Places has seen it.
    google_place_id: Mapped[str | None] = mapped_column(String(128))

    #: Google's own one-line rendering. Deliberately NOT written over `raw` —
    #: the two disagreeing is information, and the diner's own words are the
    #: ones they will recognise when they pick this row out of a list.
    formatted_address: Mapped[str | None] = mapped_column(String(MAX_ADDRESS))

    # The parts a map cannot know, because they are inside the building.
    house_number: Mapped[str | None] = mapped_column(String(40))
    floor: Mapped[str | None] = mapped_column(String(40))
    landmark: Mapped[str | None] = mapped_column(String(120))

    # The parts a map does know, once one has been consulted.
    area: Mapped[str | None] = mapped_column(String(120))
    city: Mapped[str | None] = mapped_column(String(80))
    #: Google's `administrative_area_level_1`. Added because Pidge's
    #: create-order refuses without it and `city`/`pincode` alone were never
    #: enough — see `app/delivery/pricing.py:dropoff_from_address`, which used
    #: to read a column that did not exist.
    state: Mapped[str | None] = mapped_column(String(80))
    pincode: Mapped[str | None] = mapped_column(String(12))

    #: THE REASON THE STRUCTURED HALF OF THIS TABLE EXISTS AT ALL. A distance
    #: check against `restaurants.latitude/longitude` is what turns
    #: `cannot_deliver` from something a kitchen discovers into something a
    #: diner is told before they wait. Null means the check is skipped, which
    #: is the honest behaviour for an address nothing has geocoded.
    latitude: Mapped[float | None] = mapped_column(Float)
    longitude: Mapped[float | None] = mapped_column(Float)

    # ---------------------------------------------------------------- lifetime
    #
    # Bumped on every order, and the picker sorts on it. A diner who moved does
    # not have to delete the old address for the new one to come first.
    last_used_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    #: Set rather than deleted. See the module docstring.
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )

    @property
    def line(self) -> str:
        """The single line a rider is read.

        `raw` and not `formatted_address`, for the same reason the column
        comment gives: the diner's own words are the ones that match the
        building. Google's version is kept for matching and geocoding, not for
        reading aloud at a gate.
        """
        parts = [p for p in (self.house_number, self.raw) if p]
        line = ", ".join(parts)
        if self.landmark:
            line = f"{line} (near {self.landmark})"
        return line[:MAX_ADDRESS]

    def snapshot(self) -> dict:
        """This address, frozen into the shape `orders` stores it in.

        A COPY, and the whole point of it: `Order` keeps its own columns so that
        editing or deleting the address book cannot rewrite where a past order
        went. Lives on the model rather than in `app/chat/address.py` so that
        `app/orders/service.py` can reach it without the orders layer importing
        the chat layer.

        Structured keys are omitted when empty rather than written as null, so
        the console can render what is known without probing eight fields.
        """
        parts = {
            key: value
            for key, value in (
                ("house_number", self.house_number),
                ("floor", self.floor),
                ("landmark", self.landmark),
                ("area", self.area),
                ("city", self.city),
                ("state", self.state),
                ("pincode", self.pincode),
                ("formatted_address", self.formatted_address),
                ("google_place_id", self.google_place_id),
            )
            if value
        }
        return {
            "delivery_address_text": self.line,
            "delivery_address": parts or None,
            "delivery_lat": self.latitude,
            "delivery_lng": self.longitude,
            "diner_address_id": self.id,
        }
