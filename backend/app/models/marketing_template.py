"""Where each restaurant's marketing templates stand with Meta.

⚠️ **A TABLE RATHER THAN COLUMNS ON `whatsapp_accounts`.** The flow ids next
door are three columns because there are three flows and there will not be a
fourth this year. Template shapes are a catalogue — `app/marketing/templates.py`
holds three today and adding a fourth should be one entry in a tuple, not a
migration on a live table.

⚠️ **AND IT IS A CACHE OF META'S ANSWER, NOT THE ANSWER.** Meta owns the
status: a template can be APPROVED on Tuesday and PAUSED on Thursday because
recipients reported it, and nothing tells us at the moment it happens. So every
row carries `checked_at`, the send path treats a stale APPROVED as a claim
rather than a fact, and a send that Meta refuses updates this rather than
retrying into the same wall. README §2's rule — *"always verify against the
dashboard before concluding something is missing"* — applied to a status we
cache for speed.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

#: The one status a campaign may be sent on. Meta's vocabulary, not ours.
APPROVED = "APPROVED"

#: Statuses that mean "not now, and not by waiting either" — a human has to
#: rewrite or appeal. Distinguished from PENDING so the console can tell an
#: owner whether to wait or to act.
TERMINAL = frozenset({"REJECTED", "DISABLED", "PAUSED"})


def _now() -> datetime:
    return datetime.now(UTC)


class MarketingTemplate(Base):
    __tablename__ = "marketing_templates"
    __table_args__ = (
        # One row per shape per restaurant. The pair IS the identity.
        UniqueConstraint(
            "restaurant_id", "shape_key", name="uq_marketing_template_shape"
        ),
        Index("ix_marketing_templates_status", "restaurant_id", "status"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    #: The key from `app/marketing/templates.py:SHAPES`.
    #:
    #: ⚠️ NOT A FOREIGN KEY AND NOT AN ENUM. The catalogue lives in code, and a
    #: database enum would mean a migration every time a shape is added — which
    #: is the cost this table was chosen to avoid. A key that no longer exists
    #: in the catalogue reads as an unknown shape and is skipped, which is the
    #: correct behaviour for a shape that was retired.
    shape_key: Mapped[str] = mapped_column(String(32))

    #: The name as submitted, kept so a row can be found on Meta's dashboard
    #: even after the catalogue renames its shape.
    template_name: Mapped[str] = mapped_column(String(64))
    language: Mapped[str] = mapped_column(String(16), default="en")

    #: Meta's own word: PENDING, APPROVED, REJECTED, DISABLED, PAUSED.
    #: Uppercased on the way in; never translated into ours.
    status: Mapped[str] = mapped_column(String(24), default="PENDING")

    #: Why Meta said no, verbatim where it says anything at all.
    #:
    #: ⚠️ STORED AS RECEIVED, for the reason the 2026-08-27 currency incident
    #: settled: Meta's failure text is an instruction addressed to whoever must
    #: fix it, and a paraphrase loses the specificity.
    rejection_reason: Mapped[str | None] = mapped_column(String(300))

    submitted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    #: When this status was last read back from Meta. See the module docstring.
    checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    @property
    def sendable(self) -> bool:
        return self.status == APPROVED

    @property
    def waiting(self) -> bool:
        """Still with Meta — the console says "wait", not "do something"."""
        return self.status not in TERMINAL and self.status != APPROVED
