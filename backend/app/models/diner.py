"""The diner, as a person rather than as one restaurant's customer.

**This is the only table in the schema with no `restaurant_id`, and that is the
whole point of it.** Everywhere else, row-level tenant scoping is the property
that keeps one restaurant's data out of another's (README §7,
`app/core/tenancy.py`). Here it is deliberately absent: a taste profile that
could not outlive a single tenant would not be a cross-restaurant profile.

Because the exception is deliberate it is also narrow. Nothing tenant-owned
lands in this table — no order, no dish, no amount, no restaurant reference. It
holds an identity, a consent decision, and (from Phase 2) a preference vector.
The tenant-scoped provenance needed for audit and erasure lives on the edge
rows in `taste.py`, which the profile read path never exposes.

Existing tables key diners by a bare `diner_wa_id` string and keep doing so.
This joins on `wa_id` rather than adding a foreign key to `carts`, `orders`,
`diner_sessions` and `processed_messages`, because backfilling four live tables
to gain a join that string equality already provides is risk without payoff.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import DateTime, Index, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, VectorColumn
from app.models.exemplar_vector import EMBEDDING_DIM

# Bump when what gets SHARED changes, not when this file changes. A diner
# consented to a specific description of the sharing; widening it silently
# would make the earlier consent cover something it never described.
CONSENT_VERSION = 1


def _now() -> datetime:
    return datetime.now(UTC)


class Diner(Base):
    """One person across every NOKVO Dine restaurant."""

    __tablename__ = "diners"
    __table_args__ = (
        Index("ix_diners_wa_id", "wa_id", unique=True),
        # Phase 2 (`SIMILAR_TO`) reads this. Declared now because adding an HNSW
        # index to a populated table later is an expensive rebuild, and empty is
        # the cheapest time to pay for it.
        Index(
            "ix_diners_taste_embedding_hnsw",
            "taste_embedding",
            postgresql_using="hnsw",
            postgresql_ops={"taste_embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    # WhatsApp id. Globally unique per Meta and already the diner's identity on
    # every other table, so it needs no mapping layer.
    wa_id: Mapped[str] = mapped_column(String(32))

    # ---------------------------------------------------------------- consent
    #
    # Three states, and the difference between two of them matters: NULL in both
    # columns means "not asked yet" and is askable, while `declined_at` set means
    # "asked and said no" and must never be asked again. Collapsing them into one
    # boolean would make a declining diner get the prompt on every restaurant
    # they ever text.
    taste_sharing_consent_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    taste_sharing_declined_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True)
    )
    consent_version: Mapped[int | None] = mapped_column(Integer)

    # ------------------------------------------------------------- Phase 2
    # The diner's preference vector. Nullable and unwritten in Phase 1 — see the
    # roadmap in the plan. Present in the schema so that turning on similar-diner
    # recommendation is a backfill rather than a migration on a live table.
    taste_embedding: Mapped[list[float] | None] = mapped_column(
        VectorColumn(EMBEDDING_DIM), nullable=True
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    @property
    def shares_across_restaurants(self) -> bool:
        """May this diner's tastes be read at a restaurant they have not visited?

        Consent is checked against the CURRENT version. A diner who agreed to
        version 1 has not agreed to whatever version 2 describes, so a bump
        withdraws sharing until they are asked again — failing closed, which is
        the same direction `require_agent_key` and the tenancy helper fail.
        """
        return (
            self.taste_sharing_consent_at is not None
            and self.consent_version == CONSENT_VERSION
        )

    @property
    def may_be_asked_for_consent(self) -> bool:
        """Never re-ask someone who said no."""
        if self.taste_sharing_declined_at is not None:
            return False
        return not self.shares_across_restaurants
