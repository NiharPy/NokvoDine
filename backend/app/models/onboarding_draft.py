"""A half-finished onboarding, parked so a rep can come back to it.

⚠️ **THIS IS NOT THE DRAFTS TABLE `app/kyc/staging.py` REJECTED.** That note
turned down a drafts table for DOCUMENTS, on the grounds that a nullable
`restaurant_id` on "the one table whose whole job is 'this document belongs to
that business'" is the wrong shape. Nothing here points at a restaurant at all:
there is no restaurant yet, and that is the entire point. Documents still travel
as signed handles.

⚠️ **AND IT IS NOT A RESTAURANT, WHICH IS THE LINE §124 DREW.** A row here holds
no slug, takes no name, has no subscription, is invisible to diners and to the
restaurant list, and cannot trade. The first thing that becomes real is still
the create call on the wizard's own pay step. What this removes is only the
browser's monopoly on the work in between.

WHY A SERVER TABLE RATHER THAN localStorage

`components/admin/onboarding/persist.ts` mirrors the draft into sessionStorage
and argues, correctly, against localStorage: a draft that outlives the tab is a
stale draft silently seeding the NEXT restaurant onboarded on that laptop, and
it leaves a business's PAN sitting in whatever browser profile happened to be
used. Both objections are about an IMPLICIT draft on a SHARED machine.

An explicit, named, server-side draft answers both and adds what neither local
option can: a rep whose laptop died, or who is standing in a second restaurant
with a different machine, still has their work.

⚠️ **WHAT IS DELIBERATELY NOT IN `payload`.**

    bank details    stripped by the browser before saving AND stripped again
                    here — see `scrub`. An account number is not something to
                    hold for a deal nobody has agreed to, and the existing rule
                    ("This number is not saved in the browser draft") should not
                    quietly loosen because the storage moved.
    a restaurant id a draft is pre-creation by definition. A rep who got as far
                    as paying has a restaurant, and its own console page is
                    where that is finished.

⚠️ **`payload` IS OPAQUE JSON AND THAT IS THE RIGHT SHAPE.** It is the wizard's
form state, not a domain object: the browser owns what a half-filled form means,
and every field added to `Draft` would otherwise need a column and a migration
to be parkable. The server's job here is custody and scrubbing, not validation —
`load` in `persist.ts` already completes an older shape against `EMPTY_DRAFT`,
which is the check that actually matters and the only one that can be made where
the form lives.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base, JSONColumn

#: Keys never stored, whatever the browser sends. Mirrors the strip in
#: `persist.ts:save`, because a rule worth having is worth having at the
#: boundary too — the same argument `RestaurantCreate` makes about the wizard's
#: validation being a convenience and the schema being the rule.
BANK_KEYS = ("bank_account_number", "bank_ifsc", "bank_account_holder")

#: A generous ceiling on the parked form. The draft is a few dozen short
#: strings plus up to eight document handles; anything approaching this is a
#: caller doing something else, and an unbounded JSON column on a
#: superadmin-writable route is a row somebody can make arbitrarily large.
MAX_PAYLOAD_BYTES = 64 * 1024


def scrub(payload: dict) -> dict:
    """The payload as it may be stored: no bank details, at any depth we use.

    ⚠️ IT REACHES INTO `draft` BECAUSE THAT IS WHERE THEY LIVE. `Draft` spreads
    `BankDetails` flat, so the keys sit on `payload["draft"]` rather than at the
    top level. A scrub that only swept the top level would pass every real
    payload through untouched and look like it worked.
    """
    cleaned = dict(payload)
    draft = cleaned.get("draft")
    if isinstance(draft, dict):
        cleaned["draft"] = {
            key: ("" if key in BANK_KEYS else value) for key, value in draft.items()
        }
    for key in BANK_KEYS:
        cleaned.pop(key, None)
    return cleaned


class OnboardingDraft(Base):
    """One parked onboarding, owned by the staff member who saved it."""

    __tablename__ = "onboarding_drafts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)

    #: Who saved it. ⚠️ RECORDED BUT NOT A PERMISSION: every one of these
    #: routes is superadmin-only and a superadmin can already see every
    #: restaurant, so a draft a colleague started is one they may finish —
    #: which is the point when the rep who began it is on leave. The column
    #: answers "whose visit was this", which is what a list of drafts needs to
    #: show.
    #:
    #: `ondelete="CASCADE"`: a deleted staff account's parked drafts are of no
    #: use to anybody, and a row pointing at nobody is worse than no row.
    created_by_user_id: Mapped[int] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )

    #: The restaurant name as typed, purely so the list is readable. ⚠️ NOT
    #: UNIQUE AND NOT A SLUG. Two reps may both have a half-finished "Paradise
    #: Biryani", and a uniqueness rule here would make parking a draft fail for
    #: a reason that has nothing to do with the draft.
    name: Mapped[str] = mapped_column(String(120), default="")

    #: Which step the rep was on, so the list can say "Ops · 2 days ago". The
    #: wizard decides what it means; this is a label, and `persist.ts` still
    #: refuses to RESTORE onto a step that writes.
    step: Mapped[str] = mapped_column(String(32), default="business")

    payload: Mapped[dict] = mapped_column(JSONColumn, default=dict)

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), default=lambda: datetime.now(UTC)
    )
    #: Bumped on every save, and what the list sorts by — a rep looking for
    #: "the one I was just doing" wants it at the top.
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        default=lambda: datetime.now(UTC),
        onupdate=lambda: datetime.now(UTC),
    )
