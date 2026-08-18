"""Restaurant — the tenant.

Every other row in the console hangs off one of these. Fields mirror the
top-level keys of `menu.json`, which is what seeds it.
"""

from datetime import UTC, datetime

from sqlalchemy import BigInteger, DateTime, Integer, Numeric, String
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

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    categories: Mapped[list["MenuCategory"]] = relationship(  # noqa: F821
        back_populates="restaurant", cascade="all, delete-orphan"
    )
