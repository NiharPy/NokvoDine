"""A kitchen asking to join the network, before it is a restaurant.

WHAT THIS IS NOT. `restaurants` is the tenant table: a row there has a slug, a
plan, KYC documents, a WhatsApp number and a console someone signs into. None
of that exists when an owner fills in a form on a marketing page, and creating
a half-built `Restaurant` to hold seven fields would put rows into the tenant
table that no onboarding step ever completes — visible to `/api/discovery`,
counted by every admin list, and indistinguishable from a real kitchen that
stalled halfway. A lead is its own thing until a rep decides otherwise.

⚠️ THE ONE FIELD THAT IS CANONICALISED IS THE PHONE, and it is the one that
matters. README §41 and `app/identity/phone.py` record what a raw number costs:
the same human reached a different restaurant, or none, depending on whether
they typed their country code. A lead's phone is how a rep finds them again and
how this row is later matched to an onboarding, so it is stored E.164 the same
way `restaurants.owner_phone` is. Everything else is prose a human typed and is
stored as they typed it.

⚠️ NO FOREIGN KEY TO `restaurants`, IN EITHER DIRECTION. A lead that onboards
is recorded by moving `status` to `onboarded`, not by linking rows. The link
would be wrong as often as right: one owner submits for two outlets, a rep
onboards a kitchen that never filled the form in, and a lead that is declined
must survive with its reason intact. `status` answers "what happened to this",
which is the only question the table exists for.
"""

from __future__ import annotations

import enum
from datetime import UTC, datetime

from sqlalchemy import DateTime, Enum, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base


class LeadStatus(str, enum.Enum):
    """Where a rep has got to with this kitchen.

    A closed vocabulary rather than free text because the staff list filters on
    it and a typo would silently hide a lead nobody then calls.

    `contacted` is deliberately one state and not three (called / messaged /
    met). The distinction a rep needs is "has anyone picked this up", and a
    finer ladder would be filled in inconsistently by the second week.
    """

    new = "new"
    contacted = "contacted"
    onboarded = "onboarded"
    declined = "declined"


class PartnerLead(Base):
    """One submission of the join-the-network form."""

    __tablename__ = "partner_leads"

    id: Mapped[int] = mapped_column(primary_key=True)

    restaurant_name: Mapped[str] = mapped_column(String(160))
    owner_name: Mapped[str] = mapped_column(String(120))

    #: E.164 digits, no '+'. `app/identity/phone.py` decides what that means.
    phone: Mapped[str] = mapped_column(String(20), index=True)

    #: "Banjara Hills, Hyderabad". A neighbourhood, not a geocoded address:
    #: this is a rep working out whether to drive there, and asking a form on a
    #: marketing page for a verified address (README §75) would cost a Places
    #: lookup and a permission prompt to answer a question worth one line.
    area: Mapped[str] = mapped_column(String(160))

    cuisine: Mapped[str | None] = mapped_column(String(160), default=None)

    #: A band, as a string, and NOT an enum on purpose. The vocabulary here is
    #: a marketing guess that will be re-cut after the first fifty leads, and
    #: on Postgres an enum makes each re-cut a migration. `LeadStatus` above IS
    #: an enum because it is a state machine the code branches on; this is a
    #: label a human reads. The allowed set lives in `app/schemas/partner.py`,
    #: where the form's own options are also defined.
    daily_orders: Mapped[str | None] = mapped_column(String(40), default=None)

    notes: Mapped[str | None] = mapped_column(Text, default=None)

    status: Mapped[LeadStatus] = mapped_column(
        Enum(LeadStatus, name="lead_status", native_enum=False, length=20),
        default=LeadStatus.new,
        index=True,
    )

    #: Free text a rep writes after speaking to them. Separate from `notes`,
    #: which is what the owner themselves typed — overwriting one with the
    #: other would destroy the only unprompted thing in the row.
    rep_notes: Mapped[str | None] = mapped_column(Text, default=None)

    #: Which surface produced this. One value today ('partners_page'); a stall
    #: at a food expo or a referral link would be the second, and a column
    #: added later cannot be backfilled for rows that predate it.
    source: Mapped[str] = mapped_column(String(40), default="partners_page")

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )

    __table_args__ = (
        # The staff list is "newest first, optionally filtered by status", and
        # that is the whole access pattern. One composite index serves it;
        # the `status` and `phone` indexes above serve the filter and the
        # duplicate check respectively.
        Index("ix_partner_leads_status_created", "status", "created_at"),
    )

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"<PartnerLead {self.id} {self.restaurant_name!r} {self.status.value}>"
