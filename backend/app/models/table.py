"""A table a diner can sit at, and the code printed on it.

The first half of README §189. A row here is a physical table with a QR sticker
on it; scanning that sticker is how the diner's first message says which table
they are at, which `app/dine_in/codes.py` explains.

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
    Integer,
    String,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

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
