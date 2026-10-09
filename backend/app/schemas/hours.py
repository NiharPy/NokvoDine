"""When this kitchen is open, as the console sends and reads it."""

from __future__ import annotations

from datetime import time

from pydantic import BaseModel, Field, model_validator


class HoursIn(BaseModel):
    """The kitchen's clock: when it takes orders, and how long it takes.

    ⚠️ **BOTH TIMES OR NEITHER, REFUSED HERE RATHER THAN SAVED HALF.**
    `admission.is_open_at` treats one missing time as "always open", so a form
    that saved only `opens_at` would look configured and behave exactly as
    though it were not — the onboarding wizard refuses the same pair for the
    same reason (`onboarding/draft.ts`), and that refusal must not be the only
    one, because this route is reachable without it.

    ⚠️ **AND `prep_time_minutes` IS REQUIRED WHILE THE TIMES ARE NULLABLE, WHICH
    LOOKS INCONSISTENT AND IS THE POINT.** `restaurants.prep_time_minutes` is
    NOT nullable — it defaults to 30 — so there is no "clear it" to express, and
    an optional field here would have to mean "leave it alone". That would put
    two different meanings of `null` in one schema: clear for a time, keep for a
    number. Requiring it means this body is always the whole picture, and the
    only caller already knows the value because the route returns it.
    """

    opens_at: time | None = None
    closes_at: time | None = None

    #: Minutes from accepting an order to the food being ready.
    #:
    #: ⚠️ **BOUNDED AS `onboarding/draft.ts` BOUNDS IT** — a whole number up to
    #: 600 — so the wizard and the settings form refuse the same thing. Zero is
    #: legal: a counter that hands over instantly is a real kitchen.
    prep_time_minutes: int = Field(ge=0, le=600)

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
    #: Minutes from accepting an order to the food being ready.
    prep_time_minutes: int
    #: Whether the kitchen is open at this moment, in its own timezone — so the
    #: console can say what a diner would see rather than make staff work it out
    #: from two times and a clock.
    open_now: bool
    timezone: str
