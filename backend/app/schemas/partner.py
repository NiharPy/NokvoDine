"""What the join-the-network form may send, and what staff read back.

⚠️ THE INBOUND MODEL IS THE ONLY UNAUTHENTICATED WRITE SURFACE IN THIS
CODEBASE that a stranger reaches with a body. `app/api/discovery.py` is public
and read-only; `/api/diner/*` carries a shared secret; everything else needs a
session. So the bounds here are the gate, not a formality: every field has a
maximum length, the free-text field has the smallest one that still lets an
owner say something useful, and nothing accepts a structure that could grow.
"""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.identity.phone import to_e164
from app.models.partner_lead import LeadStatus

#: The bands the form offers, and the only values the column accepts.
#:
#: ⚠️ THE FORM'S OPTIONS AND THIS TUPLE ARE THE SAME LIST, and the frontend
#: reads it from `GET /api/partners/options` rather than hardcoding a copy.
#: Two hand-maintained copies of a vocabulary is how "Not delivering yet"
#: becomes a 422 on the one lead that most wants answering.
DAILY_ORDER_BANDS = (
    "Under 20",
    "20 - 60",
    "60 - 150",
    "Over 150",
    "Not delivering yet",
)

DailyOrders = Literal[
    "Under 20",
    "20 - 60",
    "60 - 150",
    "Over 150",
    "Not delivering yet",
]


class ApplyIn(BaseModel):
    """One submission of the form on `/partners`."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    restaurant_name: str = Field(min_length=1, max_length=160)
    owner_name: str = Field(min_length=1, max_length=120)
    phone: str = Field(min_length=6, max_length=20)
    area: str = Field(min_length=1, max_length=160)

    cuisine: str | None = Field(default=None, max_length=160)
    daily_orders: DailyOrders | None = None

    #: Long enough for "we have two riders and we are already on Swiggy, and
    #: the second outlet opens in November", short enough that the column is
    #: never a place to paste a menu.
    notes: str | None = Field(default=None, max_length=1_000)

    @field_validator("phone")
    @classmethod
    def _canonical(cls, value: str) -> str:
        """E.164 digits, no '+' — `app/identity/phone.py` decides what that is.

        ⚠️ REFUSING RATHER THAN STORING WHAT WAS TYPED, which is the opposite
        of what `to_e164` does for its other callers. A login form must answer
        identically for a nonsense number so it leaks nothing; this form has no
        such duty and one opposite one — a lead whose number does not dial is a
        lead nobody can call, and the person who could still fix it is standing
        at the form right now. Telling them beats storing it and finding out a
        week later.
        """
        canonical = to_e164(value)
        if not canonical:
            raise ValueError(
                "That does not look like a phone number. "
                "Ten digits, with or without the country code."
            )
        return canonical

    @field_validator("cuisine", "notes")
    @classmethod
    def _blank_is_absent(cls, value: str | None) -> str | None:
        """An empty optional field is absent, not empty.

        The form posts every input it has, so an untouched box arrives as ''.
        Storing that makes `cuisine IS NULL` and `cuisine = ''` two different
        ways of saying nothing, and every later query has to know both.
        """
        return value or None


class ApplyOut(BaseModel):
    """What the form is told. Deliberately almost nothing.

    ⚠️ NO ID, NO ROW, NO ECHO OF THE SUBMISSION. This endpoint is open to the
    internet, so anything it returns is something a stranger can enumerate or
    confirm. `received` is the same for a fresh lead and for the second tap of
    a double-tapped button — see `app/api/partners.py` on why those must be
    indistinguishable from out here.
    """

    received: bool = True


class OptionsOut(BaseModel):
    """The vocabulary the form renders its select from."""

    daily_orders: list[str]


class LeadOut(BaseModel):
    """One lead, as the staff console sees it."""

    model_config = ConfigDict(from_attributes=True)

    id: int
    restaurant_name: str
    owner_name: str
    phone: str
    area: str
    cuisine: str | None
    daily_orders: str | None
    notes: str | None
    status: LeadStatus
    rep_notes: str | None
    source: str
    created_at: datetime
    updated_at: datetime


class LeadPage(BaseModel):
    """A page of leads, plus the counts the list header shows.

    The counts are of ALL leads, not of this page — a header that said "3 new"
    because three happened to be on screen would be worse than no header.
    """

    leads: list[LeadOut]
    total: int
    by_status: dict[str, int]


class LeadPatch(BaseModel):
    """What a rep may change. Nothing the owner typed."""

    model_config = ConfigDict(str_strip_whitespace=True, extra="forbid")

    status: LeadStatus | None = None
    rep_notes: str | None = Field(default=None, max_length=2_000)
