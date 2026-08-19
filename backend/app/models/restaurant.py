"""Restaurant — the tenant.

Every other row in the console hangs off one of these. Fields mirror the
top-level keys of `menu.json`, which is what seeds it.
"""

from datetime import UTC, datetime, time

from sqlalchemy import (
    BigInteger,
    Boolean,
    DateTime,
    Integer,
    Numeric,
    String,
    Time,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.db import Base


class Restaurant(Base):
    __tablename__ = "restaurants"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    slug: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120))
    cuisine: Mapped[str | None] = mapped_column(String(80))
    hours: Mapped[str | None] = mapped_column(String(80))
    delivery_area: Mapped[str | None] = mapped_column(String(200))

    # Integer paise. See README §5 — never floats.
    delivery_fee_paise: Mapped[int] = mapped_column(BigInteger, default=0)
    min_order_paise: Mapped[int] = mapped_column(BigInteger, default=0)

    # Exact, not float: this multiplies money.
    tax_rate: Mapped[float] = mapped_column(Numeric(5, 4), default=0)
    prep_time_minutes: Mapped[int] = mapped_column(Integer, default=30)

    # ------------------------------------------------------ operating rules
    #
    # `hours` above stays exactly as it is: a human-readable string the composer
    # shows a diner ("11:00 - 23:00"). These are the machine-readable version,
    # added because nothing could READ that string — an order at 3am was
    # accepted without complaint.
    #
    # Nullable on purpose. A restaurant that has not configured hours is treated
    # as always open, which is the behaviour every existing row has today; this
    # must not retroactively close anyone.
    opens_at: Mapped[time | None] = mapped_column(Time)
    closes_at: Mapped[time | None] = mapped_column(Time)
    # IANA name. Stored per restaurant rather than assumed, because "is it open"
    # is a question about local time and the server's clock is not evidence.
    timezone: Mapped[str] = mapped_column(String(48), default="Asia/Kolkata")

    # The manual switch, for a kitchen that is open but cannot take more —
    # a fryer down, a wedding order in. Independent of hours on purpose:
    # "closed now" and "not taking orders" are different sentences to a diner.
    accepts_orders: Mapped[bool] = mapped_column(Boolean, default=True)

    # Live orders (awaiting acceptance or being cooked) allowed at once.
    # 0 means no limit, which is what every existing restaurant gets.
    max_concurrent_orders: Mapped[int] = mapped_column(Integer, default=0)

    # How long the restaurant has to accept before the order is auto-cancelled.
    # PER RESTAURANT, not a global constant: this timer destroys real orders, so
    # a slow kitchen must be able to raise it rather than being told what its
    # own service level is. Generous by default.
    acceptance_sla_minutes: Mapped[int] = mapped_column(Integer, default=20)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    categories: Mapped[list["MenuCategory"]] = relationship(  # noqa: F821
        back_populates="restaurant", cascade="all, delete-orphan"
    )
