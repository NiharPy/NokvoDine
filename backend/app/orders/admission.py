"""Whether an order may be placed at all — checked before anything is written.

Refusing well is a feature. An order accepted at 3am for a dish that sold out at
9pm is not a sale, it is a phone call the restaurant has to make and a diner who
waits for food that is not coming. Until now nothing checked either: an order
could be placed at any hour, because `restaurants.hours` is a human-readable
string that no code reads.

Every refusal carries a **specific, actionable sentence**. "We're closed right
now — we open at 11am" tells a diner what to do. "Could not place order" does
not, and it is the kind of message that ends a customer relationship over a
solvable problem.

`is_open_at()`, `local_now()` and `check()` are importable on their own:
discovery asks the same "is this kitchen open" question for a card as this
module asks before writing an order, and one answer is better than two.
`is_open_at()` and `check()` are pure functions of their arguments. Opening hours
are the sort of logic that looks obvious and is not — see the overnight case
below — so they are testable without a database or a clock.
"""

from __future__ import annotations

import enum
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, time
from typing import TYPE_CHECKING
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

if TYPE_CHECKING:  # pragma: no cover - import cycle, types only
    from app.menu.inventory import Shortfall

log = logging.getLogger("nokvo.orders.admission")


class Refusal(str, enum.Enum):
    closed = "CLOSED"
    paused = "PAUSED"
    at_capacity = "AT_CAPACITY"
    unavailable_items = "UNAVAILABLE_ITEMS"
    #: The dish is on the menu, but the kitchen does not have as many portions
    #: as the cart asks for. Distinct from `unavailable_items`, which is a dish
    #: that cannot be served at all — "we have 2, not 5" is a different
    #: sentence and a different action for the diner.
    short_portions = "SHORT_PORTIONS"


@dataclass(frozen=True, slots=True)
class Admission:
    allowed: bool
    refusal: Refusal | None = None
    message: str = ""

    @staticmethod
    def ok() -> "Admission":
        return Admission(True)


def local_now(timezone: str) -> datetime:
    """Now, in the restaurant's own timezone.

    "Is it open" is a question about local time, and the server's clock is not
    evidence — a container in another region would close a Hyderabad kitchen at
    the wrong hour. An unknown timezone name falls back to UTC rather than
    raising: a misconfigured timezone must not be able to stop a restaurant
    taking orders.
    """
    try:
        return datetime.now(ZoneInfo(timezone or "UTC"))
    except (ZoneInfoNotFoundError, ValueError):
        log.warning("unknown timezone %r; falling back to UTC", timezone)
        return datetime.now(UTC)


def is_open_at(
    now: time, opens_at: time | None, closes_at: time | None
) -> bool:
    """Is the kitchen open at this local time?

    **Overnight hours are the whole reason this is a function.** A kitchen open
    18:00–02:00 is entirely normal, and the obvious `opens <= now <= closes` says
    it is *never* open — 23:00 is not between 18:00 and 02:00 by that test, and
    neither is 01:00. When `closes_at` is earlier than `opens_at` the window
    wraps midnight and the test inverts to an OR.

    Unconfigured hours mean always open. Every restaurant row that exists today
    has NULLs here, and this feature must not retroactively close any of them.
    """
    if opens_at is None or closes_at is None:
        return True
    if opens_at == closes_at:
        return True  # a 24-hour kitchen, expressed the way people expect
    if opens_at < closes_at:
        return opens_at <= now < closes_at
    # Wraps midnight: open from `opens_at` to the end of the day, and from the
    # start of the day to `closes_at`.
    return now >= opens_at or now < closes_at


def _friendly(t: time) -> str:
    """"11am", "6:30pm" — how a person says a time, not how a database stores it."""
    hour = t.hour % 12 or 12
    suffix = "am" if t.hour < 12 else "pm"
    return f"{hour}:{t.minute:02d}{suffix}" if t.minute else f"{hour}{suffix}"


def sentence_for(opens_at: time | None, closes_at: time | None) -> str | None:
    """`restaurants.hours`, built from the two clock times. None when unset.

    ⚠️ **TWO COLUMNS DESCRIBE THIS KITCHEN'S HOURS AND ONLY ONE OF THEM IS
    ENFORCED, WHICH IS WHY THIS EXISTS.** `opens_at`/`closes_at` are what
    `is_open_at` reads to refuse an order; `hours` is a SENTENCE a diner is
    shown — `render._hours` puts it in the greeting as "open 11am – 11pm" and
    nothing can read it back. Changing the times without rebuilding the sentence
    leaves the greeting advertising hours the kitchen no longer keeps, and the
    diner finds out by being refused.

    ⚠️ **AND IT USES `_friendly`, SO THE ADVERTISEMENT AND THE REFUSAL AGREE.**
    `closed_now` tells somebody "we open at 11am" in those words; a sentence
    built with `%H:%M` here would say "11:00 – 23:00" on the greeting and
    "11am" on the refusal, for one pair of times.

    ⚠️ **THE BROWSER BUILDS THIS STRING TOO**, in
    `frontend/.../onboarding/draft.ts:draftToInput`, as `"{opens}–{closes}"` off
    the raw inputs. That is a second definition and the two do not match — it
    renders 24-hour times. Left alone here rather than reached into: onboarding
    posts the sentence it built to `POST /restaurants`, so converging them means
    changing what that route accepts, which is a wider change than a settings
    form. Recorded so the next reader knows the disagreement is known.
    """
    if opens_at is None or closes_at is None:
        return None
    if opens_at == closes_at:
        # The 24-hour kitchen `is_open_at` already recognises. "11am – 11am"
        # reads as a mistake; this says what it means.
        return "24 hours"
    return f"{_friendly(opens_at)} – {_friendly(closes_at)}"


def short_portions(shortfalls: list["Shortfall"]) -> Admission:
    """The refusal for "we have some, but not that many".

    ⚠️ **LIVES HERE RATHER THAN IN `app/menu/inventory.py`, WHICH IS WHERE IT
    IS RAISED.** Every sentence a diner can be refused with is in this module,
    so "what can the bot say when it won't take an order" is one file to read
    rather than a grep. The portion counter decides *whether*; this decides
    *how it is put*.

    ⚠️ **AND IT IS NOT A BRANCH OF `check()`.** `check()` is a pure function of
    a read-only snapshot, and a portion shortfall cannot be known that way
    without a race — only the guarded UPDATE in `app/menu/inventory.py:reserve`
    can answer it, and by then the gate has already run. So the portion refusal
    is produced at the point of reservation and shaped here.

    Names the number in every case, because "not enough" leaves a diner
    guessing at what to type next. A dish down to zero between the gate and the
    reservation is phrased as sold out rather than as "0 left", which reads
    like a bug.
    """
    parts: list[str] = []
    for short in shortfalls:
        if short.remaining <= 0:
            parts.append(f"{short.name} just sold out")
        else:
            portions = "portion" if short.remaining == 1 else "portions"
            parts.append(
                f"we have {short.remaining} {portions} of {short.name} left, "
                f"not {short.wanted}"
            )

    return Admission(
        False,
        Refusal.short_portions,
        f"Sorry — {_join(parts)}. Adjust the quantity and I'll place it.",
    )


def _join(parts: list[str]) -> str:
    """"a", "a and b", "a, b and c" — how a person lists things."""
    if len(parts) == 1:
        return parts[0]
    return f"{', '.join(parts[:-1])} and {parts[-1]}"


def check(
    *,
    restaurant_name: str,
    opens_at: time | None,
    closes_at: time | None,
    timezone: str,
    accepts_orders: bool,
    max_concurrent_orders: int,
    live_order_count: int,
    unavailable_names: list[str],
    now: datetime | None = None,
) -> Admission:
    """The gate. Pure, so every refusal is testable without a database.

    Order matters: the checks run cheapest-and-most-explanatory first, and a
    diner is told the single most useful reason rather than all of them.
    """
    local = now or local_now(timezone)

    # Availability first. It is the most specific thing we can say, and the one
    # the diner can act on immediately by changing their order.
    if unavailable_names:
        names = ", ".join(unavailable_names)
        plural = "those are" if len(unavailable_names) > 1 else "that's"
        return Admission(
            False,
            Refusal.unavailable_items,
            f"Sorry — {names} just went off the menu, so {plural} not available "
            f"right now. Take it out and I'll place the rest.",
        )

    if not accepts_orders:
        # Distinct from `closed` on purpose: "we're not taking orders" and
        # "we're shut" are different sentences, and conflating them tells a
        # diner to come back at 11am when the kitchen is open and simply full.
        return Admission(
            False,
            Refusal.paused,
            f"{restaurant_name} has paused new orders for a bit. Do try again "
            f"shortly.",
        )

    if not is_open_at(local.time(), opens_at, closes_at):
        when = f" We open at {_friendly(opens_at)}." if opens_at else ""
        return Admission(
            False,
            Refusal.closed,
            f"{restaurant_name} is closed right now.{when}",
        )

    # 0 means no limit, which is what every existing restaurant has.
    if max_concurrent_orders and live_order_count >= max_concurrent_orders:
        return Admission(
            False,
            Refusal.at_capacity,
            f"The kitchen is at full capacity right now. Try again in a few "
            f"minutes and I'll get this in.",
        )

    return Admission.ok()
