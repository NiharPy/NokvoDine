"""The agreement, and evidence that the right person made it.

⚠️ THE POINT OF THIS TABLE IS WHO CLICKED, NOT THAT SOMEBODY DID. Onboarding
happens on a NOKVO rep's laptop with the owner standing beside them, and the
easy design — a checkbox the rep ticks — produces an assertion by NOKVO's own
employee that the counterparty agreed. That is not an agreement; it is NOKVO
attesting to itself, and it is worth exactly nothing in the one situation the
record exists for.

So acceptance happens on the OWNER'S OWN DEVICE, through a single-use link, and
what is recorded is what a dispute would actually ask about: which version, at
what time, from which address, in which browser.

⚠️ AND THE VERSION IS STORED, NOT DERIVED. Terms will be revised. A row that
said only "accepted" would silently come to mean "accepted the current terms",
which is a claim nobody made — the same reason `invoices` snapshots every field
it prints rather than joining to live rows.

⚠️ THE TOKEN IS HASHED, NEVER STORED. `app/self_delivery/tokens.py` sets the
rule and the reason: a link that reaches a phone over WhatsApp ends up in
backups and screenshots, so the database keeps only something to compare
against.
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

from app.core.db import Base, as_utc

#: The version a new restaurant must accept. Bumping this makes every existing
#: acceptance historical rather than invalid — see `app/api/terms.py`, which
#: decides what an out-of-date acceptance means.
#:
#: ⚠️ BUMPED TO v2 BY §124, AND THE OLD TEXT WAS NOT EDITED IN PLACE. Three
#: sentences in §4 stopped being true: "nothing is collected upfront" (the
#: first month is now taken at signup), "billed on the 1st" (the anchor is the
#: consent date), and the absence of any statement that service starts on
#: payment. Editing v1 would have changed what a past accepter agreed to, which
#: is the one thing a versioned agreement exists to prevent.
# v3 adds Cashfree diner collections and settlement authorisation (§132).
# Previous acceptances still point at their immutable original documents.
CURRENT_VERSION = "v3"


class TermsAcceptance(Base):
    """One restaurant's acceptance of one version."""

    __tablename__ = "terms_acceptances"

    __table_args__ = (
        # One acceptance per version per restaurant. Re-accepting the same
        # version is a no-op, not a second agreement.
        UniqueConstraint("restaurant_id", "version", name="uq_terms_version"),
        Index("ix_terms_acceptances_pending", "restaurant_id", "accepted_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )

    #: Which text was agreed to. See the module docstring.
    version: Mapped[str] = mapped_column(String(8))

    # ------------------------------------------------------------- the link
    #
    # Minted when the rep starts onboarding, sent to the owner, spent once.
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    #: A link that lives forever is a link that gets forwarded. Short enough
    #: that it has to be used in the same sitting, which is the sitting the
    #: owner is actually present for.
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))

    # -------------------------------------------------------- the evidence
    #
    # ⚠️ ALL NULL UNTIL ACCEPTED, WHICH IS THE STATE THAT MATTERS. A row exists
    # from the moment the link is minted, so "the owner was asked and has not
    # answered" is a fact the console can show rather than an absence it has to
    # infer.
    accepted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    #: The address the acceptance came from. Recorded because it is the one
    #: piece of evidence that distinguishes the owner's phone from the rep's
    #: laptop — which is the entire reason for this design.
    accepted_ip: Mapped[str | None] = mapped_column(String(45))
    accepted_user_agent: Mapped[str | None] = mapped_column(String(300))

    #: Typed by the person accepting, alongside the tick. Not verified against
    #: anything and not treated as if it were — it is there so the record names
    #: a human, and so that typing it is a small deliberate act.
    accepted_name: Mapped[str | None] = mapped_column(String(120))

    #: The staff member who sent the link. Not the acceptor, and stored
    #: precisely so the two can never be confused.
    sent_by_user_id: Mapped[int | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL")
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )

    @property
    def accepted(self) -> bool:
        return self.accepted_at is not None

    def live(self, *, now: datetime | None = None) -> bool:
        """Whether this link can still be used.

        An accepted row is not live — the link is spent. An expired one is not
        live either, and the two are different refusals to whoever opens it.
        """
        if self.accepted_at is not None:
            return False
        # `as_utc` because what a driver returns is the driver's decision, not
        # the column's — see its docstring; this is the third place that bit.
        return (now or datetime.now(UTC)) < as_utc(self.expires_at)
