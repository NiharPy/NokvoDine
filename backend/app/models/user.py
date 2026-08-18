"""Console user.

Names are stored lowercase so "Harish" and "harish" can't become two accounts.

`restaurant_id` is nullable for now: signup does not ask which restaurant you
belong to, so a fresh account has none until it is assigned. Every tenant-scoped
query must therefore handle the null rather than assume it.
"""

from datetime import UTC, datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


def normalize_name(name: str) -> str:
    return name.strip().lower()


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255))
    restaurant_id: Mapped[int | None] = mapped_column(
        ForeignKey("restaurants.id", ondelete="SET NULL"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
