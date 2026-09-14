"""Permission to send one restaurant's promotions to one diner.

⚠️ **TENANT-SCOPED, AND DELIBERATELY NOT ON `diners`.** `app/models/diner.py`
is the one table in the schema with no `restaurant_id`, and its docstring says
why: a taste profile that could not outlive a single tenant would not be a
cross-restaurant profile. It then draws the boundary — *"nothing tenant-owned
lands in this table"*.

Marketing consent is tenant-owned in the strongest sense there is. Agreeing to
hear from the biryani place you order from every week is not agreeing to hear
from every restaurant on the platform, and a column on `diners` would have made
it exactly that. So this is keyed `(restaurant_id, wa_id)` and unique on the
pair.

**FOUR STATES, AND THE DIFFERENCES ALL MATTER.** `Diner` already found three of
them; marketing needs a fourth, because a diner can revoke something they once
granted:

    no row at all      never asked. Askable.
    declined_at        asked, said no. Never ask again.
    consented_at       may be marketed to.
    opted_out_at       said STOP. TERMINAL — see below.

Collapsing "not asked" into "said no" would prompt a declining diner at every
restaurant they ever text, which is the mistake `Diner` calls out. Collapsing
"said no" into "said STOP" would lose the difference between somebody who never
started and somebody who asked us to stop — and only one of those is a promise
we made in writing.

⚠️ **`opted_out_at` IS TERMINAL AND SURVIVES ERASURE.** A suppression record
that can be deleted is not a suppression record: erase it and the next audience
query finds a diner with "no row at all", reads that as askable, and messages
somebody who told us to stop. So FORGET ME REVOKES marketing consent rather
than deleting it — see `app/taste/consent.py:forget`. The row that remains
holds a phone id and three timestamps, which is the least that can be kept and
still keep the promise.

`consent_version` follows `Diner.shares_across_restaurants` exactly: consent is
checked against the CURRENT version, so a bump withdraws it until the diner is
asked again. A diner agreed to a specific description of what they would
receive; widening it silently would make the earlier consent cover something it
never described.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base

#: Bump when what a consenting diner RECEIVES changes, not when this file
#: changes. Same rule, and the same reason, as `diner.CONSENT_VERSION`.
MARKETING_CONSENT_VERSION = 1


class ConsentSource(str, enum.Enum):
    """Where the answer came from, kept because they are not equally strong.

    ⚠️ `console` IS THE WEAK ONE AND IS AUDITED SEPARATELY. A restaurant
    recording consent on a diner's behalf is a claim about a conversation that
    happened somewhere this system cannot see. It is allowed because paper and
    in-person opt-ins are real, and it is distinguishable forever because if a
    complaint ever lands, "who said this diner agreed" is the first question.
    """

    #: Ticked in the cart Flow while placing an order.
    checkout = "checkout"
    #: Answered the one-time opt-in question inside the service window.
    asked = "asked"
    #: Recorded by the restaurant. See the warning above.
    console = "console"


def _now() -> datetime:
    return datetime.now(UTC)


class MarketingConsent(Base):
    __tablename__ = "diner_marketing_consent"
    __table_args__ = (
        # One answer per diner per restaurant. The pair IS the identity.
        UniqueConstraint(
            "restaurant_id", "wa_id", name="uq_marketing_consent_restaurant_diner"
        ),
        # The audience query: one restaurant, consented, not opted out.
        Index("ix_marketing_consent_audience", "restaurant_id", "consented_at"),
        # STOP arrives on a conversation, not on a campaign — it has to revoke
        # across every restaurant this diner ever agreed to.
        Index("ix_marketing_consent_wa_id", "wa_id"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    restaurant_id: Mapped[int] = mapped_column(
        ForeignKey("restaurants.id", ondelete="CASCADE"), index=True
    )
    #: The diner's WhatsApp id, joined by string equality like every other
    #: diner-keyed table. `app/models/diner.py` explains why there is no foreign
    #: key: string equality already provides the join, and backfilling live
    #: tables to gain one is risk without payoff.
    wa_id: Mapped[str] = mapped_column(String(32))

    consented_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    declined_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    opted_out_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    consent_version: Mapped[int | None] = mapped_column(Integer)
    source: Mapped[ConsentSource | None] = mapped_column(
        Enum(ConsentSource, name="marketing_consent_source", native_enum=False)
    )

    #: When the one-time in-window opt-in question was sent. Its only job is to
    #: stop it being sent twice — a diner who ignored the question has not
    #: declined, but they should not be asked again either.
    asked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=_now, onupdate=_now
    )

    @classmethod
    def allowed(cls):
        """The same rule as `may_be_marketed_to`, as a SQL expression.

        ⚠️ **ONE RULE, TWO DIALECTS, AND THEY LIVE SIDE BY SIDE SO THEY CANNOT
        DRIFT.** This is the single thing that must never disagree with itself:
        the audience query decides who is CHARGED for, and the send path
        decides who is MESSAGED. Written out twice in two modules, they would
        agree today and diverge on the first edit — and the direction that
        diverges silently is the one that messages somebody who opted out.
        """
        return (
            cls.consented_at.is_not(None)
            & cls.opted_out_at.is_(None)
            & (cls.consent_version == MARKETING_CONSENT_VERSION)
        )

    @property
    def may_be_marketed_to(self) -> bool:
        """The only question the send path is allowed to ask.

        ⚠️ THE VERSION CHECK IS PART OF IT, NOT A DETAIL. A diner who agreed to
        version 1 has not agreed to whatever version 2 describes, so a bump
        withdraws permission until they are asked again — failing closed, the
        direction `Diner.shares_across_restaurants` and `require_agent_key`
        both fail.
        """
        return (
            self.consented_at is not None
            and self.opted_out_at is None
            and self.consent_version == MARKETING_CONSENT_VERSION
        )

    @property
    def may_be_asked(self) -> bool:
        """Never re-ask somebody who said no, and never anybody who said STOP."""
        if self.opted_out_at is not None or self.declined_at is not None:
            return False
        if self.asked_at is not None:
            return False
        return not self.may_be_marketed_to
