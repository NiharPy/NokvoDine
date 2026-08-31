"""What the console sees of a support ticket, and what it may send back."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, ConfigDict, Field

from app.models.support import TicketStatus


class TicketOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    order_code: str
    #: E.164, no '+'. The restaurant replies here, so it is shown rather than
    #: hidden — this is their own diner, on their own order.
    diner_wa_id: str
    diner_name: str | None = None

    body: str
    status: TicketStatus
    #: Open for longer than the SLA. Computed server-side so the console, the
    #: ranking and the tests cannot disagree about when a ticket is late.
    overdue: bool

    response: str | None = None
    responded_by: str | None = None
    answered_at: datetime | None = None
    created_at: datetime


class TicketSummary(BaseModel):
    """The counts a console banner needs without pulling the list."""

    open: int
    overdue: int
    #: What being behind currently costs in discovery. Shown to the restaurant
    #: because a penalty they cannot see is one they cannot act on.
    ranking_penalty: int


class RespondIn(BaseModel):
    response: str = Field(min_length=1, max_length=2_000)
