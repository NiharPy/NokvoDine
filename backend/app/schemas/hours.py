"""When this kitchen is open, as the console sends and reads it."""

from __future__ import annotations

from datetime import time

from pydantic import BaseModel, model_validator


class HoursIn(BaseModel):
    """The two clock times, or neither.

    ⚠️ **BOTH OR NEITHER, REFUSED HERE RATHER THAN SAVED HALF.**
    `admission.is_open_at` treats one missing time as "always open", so a form
    that saved only `opens_at` would look configured and behave exactly as
    though it were not — the onboarding wizard refuses the same pair for the
    same reason (`onboarding/draft.ts`), and that refusal must not be the only
    one, because this route is reachable without it.
    """

    opens_at: time | None = None
    closes_at: time | None = None

    @model_validator(mode="after")
    def _both_or_neither(self) -> "HoursIn":
        if (self.opens_at is None) != (self.closes_at is None):
            raise ValueError(
                "Set both opening and closing time, or clear both — one alone "
                "cannot say whether the kitchen is open."
            )
        return self


class HoursOut(BaseModel):
    """What the console renders.

    ⚠️ **THE SENTENCE IS RETURNED, NOT SETTABLE.** `restaurants.hours` is what a
    diner is shown and `admission.sentence_for` is the one thing that writes it;
    a field here would let a restaurant advertise hours it does not keep, which
    is the exact disagreement that function exists to prevent.
    """

    opens_at: time | None
    closes_at: time | None
    #: The diner-facing line, derived. "11am – 11pm", "24 hours", or null.
    hours: str | None
    #: Whether the kitchen is open at this moment, in its own timezone — so the
    #: console can say what a diner would see rather than make staff work it out
    #: from two times and a clock.
    open_now: bool
    timezone: str
