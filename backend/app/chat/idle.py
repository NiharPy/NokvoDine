"""Forget an order the diner walked away from, rather than resume it.

A diner who says "2 biryanis", is asked for their address, and then puts the
phone down is not mid-order any more — they are gone. Nothing in this
application noticed. `DinerSession.stage` stays `await_address` forever, so the
next message that arrives, whenever it arrives, is read as an address:

    diner (Tuesday, 21:04)   2 chicken biryanis
    bot                      Where should I deliver?
    diner (Thursday, 13:20)  hi
    bot                      I couldn't find "hi" — what's the full address?

That is the bug this module ends, and it is the same shape as the four in the
plan's part A: state that outlives the intent it was recorded for. The fix is
not a new state machine, it is an EXPIRY on the one we have.

**Lazy, not swept.** The reset happens on the diner's next message, not on a
timer at minute sixteen. `app/models/messaging.py:bot_paused_until` already
records why this is the house style: "an expired value reads as 'not paused'
with no sweeper needed". The observable behaviour is identical — nobody can see
a cart between two of their own messages — and a background sweeper would be a
task to supervise, a second writer racing the webhook for the same rows, and a
source of unprompted messages to people who did not ask for one. It also means
a restart cannot miss an expiry: the clock is a stored timestamp, not a job.

⚠️ **A NULL `last_diner_message_at` FALLS BACK, IT DOES NOT GIVE UP.** Every
session predating the migration has one, and treating unknown as expired would
abandon every live cart in the table the moment this deploys. The first draft
therefore read null as "not idle" — and that made the feature untestable and
wrong in the one case that matters most: a bot switched OFF stamps nothing (the
gate returns above the stamp), so a diner who was ignored for twelve hours came
back with a null and was treated as if they had just spoken.

`processed_messages` already knows. Every delivery is claimed there before it is
dropped — including the ones the gate refuses, which is precisely why the gate
claims them — so `MAX(received_at)` for this diner is the true last time they
spoke, bot or no bot. One indexed query, only ever on the null path.

⚠️ **AN OPEN FLOW IS NOT SILENCE.** A diner can spend twenty minutes inside the
address form looking up their flat number, and their submission is the first
thing we hear. Resetting on it would reject a token the diner is holding and
throw away the form they just filled in — punishing the one diner who was
demonstrably still working. `still_working` exempts them.
"""

from __future__ import annotations

import logging
import secrets
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.cart.service import CartService
from app.core.config import settings
from app.core.db import as_utc

log = logging.getLogger("nokvo.chat.idle")

#: Stages that mean an order was in progress. A reset that fires when the diner
#: was only browsing is invisible but pointless, and it would make the metric
#: below useless for answering "how often do people abandon a real order".
#:
#: Deliberately NOT a check against `stage != "new"` — `app/catalog/intake.py`
#: owns stages this module has never heard of, and the free-form column is
#: documented as belonging to whoever writes it. An unknown stage with a cart
#: still resets; an unknown stage with no cart is left alone.
_IN_PROGRESS = frozenset({"await_address", "cart_flow"})


def window() -> timedelta | None:
    """The configured silence, or None when the reset is switched off."""
    minutes = settings.ordering_idle_reset_minutes
    return timedelta(minutes=minutes) if minutes > 0 else None


async def last_spoke(
    db: AsyncSession, session, restaurant_id: int, diner_wa_id: str
) -> datetime | None:
    """When this diner last said anything, from the best source available.

    The session column normally answers. It is null only for a diner who has
    not been heard from since the migration — or one whose messages all arrived
    while the bot was switched off — and for those the delivery ledger is the
    authority. See the second warning in the module docstring.
    """
    # ⚠️ `as_utc`, NOT `.replace(tzinfo=UTC)` — see `app/core/db.py:as_utc`.
    stamped = as_utc(session.last_diner_message_at)
    if stamped is not None:
        return stamped
    from app.models.messaging import ProcessedMessage

    return as_utc(
        (
            await db.execute(
                select(func.max(ProcessedMessage.received_at)).where(
                    ProcessedMessage.restaurant_id == restaurant_id,
                    ProcessedMessage.diner_wa_id == diner_wa_id,
                )
            )
        ).scalar()
    )


def is_idle(last: datetime | None, *, now: datetime | None = None) -> bool:
    """Whether a last-spoken time is further back than the window.

    Takes the timestamp rather than the session, so the fallback above is the
    only thing that decides where it came from.
    """
    span = window()
    if span is None or last is None:
        return False
    return (now or datetime.now(UTC)) - last > span


def still_working(session, message: dict) -> bool:
    """True when this message is the answer to a form we are still holding.

    The diner was inside our UI the whole time, so the silence was ours to
    expect. See the second warning in the module docstring.
    """
    from app.api.webhooks import flow_submission

    submission = flow_submission(message)
    if submission is None:
        return False
    token = str(submission.get("flow_token") or "")
    if not token:
        return False

    # ⚠️ `compare_digest`, NOT `==`. This only decides whether to skip an idle
    # reset, so the timing leak buys an attacker very little — but the value is
    # a live single-use flow token, the house rule is that secrets are compared
    # in constant time (`checkout.confirm`, `tokens.matches`,
    # `verify_meta_signature` all do), and a comparison that is exempt because
    # of where it happens to sit today is one refactor from being quoted as
    # precedent.
    from app.chat.navigation import _slots

    known = [session.flow_v2_token or ""]
    known.extend(
        str((slot or {}).get("flow_token") or "")
        for slot in _slots(session).values()
    )
    # Every candidate is compared, with no early exit: returning as soon as one
    # matches leaks which slot it was through timing, which is the same class
    # of leak `compare_digest` is here to close.
    return any([secrets.compare_digest(token, other) for other in known if other])


def _forget(session) -> None:
    """Drop every scrap of conversation memory. Keeps who owns the conversation.

    ⚠️ `bot_paused_until` SURVIVES ON PURPOSE. It is the owner's control over
    this conversation, set by the owner typing and nothing to do with the diner
    going quiet. Clearing it here would hand a conversation back to the bot
    because the DINER paused — exactly backwards, and it would do it silently
    in the middle of a human answering a complaint.
    """
    session.stage = "new"
    session.pending_flow = None
    session.pending_quote = None
    session.flow_v2_token = None
    session.last_added_menu_item_id = None
    session.last_referenced_menu_item_id = None
    session.last_shown_menu_item_ids = []
    session.last_operation = None


def describe(dropped: list[tuple[int, str]]) -> str:
    """The sentence the diner reads. Names the food, because they will."""
    if not dropped:
        return (
            "It had been a while, so I've started a fresh order. "
            "What would you like?"
        )
    listed = ", ".join(f"{quantity}x {name}" for quantity, name in dropped[:4])
    if len(dropped) > 4:
        listed += f", and {len(dropped) - 4} more"
    return (
        f"It had been a while, so I've cleared your earlier order ({listed}) "
        "and started fresh. Just tell me what you'd like."
    )


async def reset_if_idle(
    db: AsyncSession,
    session,
    restaurant_id: int,
    diner_wa_id: str,
    message: dict,
) -> str | None:
    """Forget a ghosted order. Returns what to tell the diner, or None.

    Called for its effect on `session` and the cart; the caller sends the
    notice BEFORE processing the message, so the diner reads the explanation
    first and the answer to what they actually said second.
    """
    last = await last_spoke(db, session, restaurant_id, diner_wa_id)
    if not is_idle(last) or still_working(session, message):
        return None

    carts = CartService(db, autocommit=False)
    cart = await carts.get_cart(restaurant_id, diner_wa_id)
    had_cart = cart is not None and bool(cart.items)
    if not had_cart and session.stage not in _IN_PROGRESS:
        # Silence with nothing in progress is just a returning diner. Reset the
        # stray memory anyway — it costs nothing and a stale
        # `last_referenced_menu_item_id` is how "make it two" resolves to a
        # dish from last week — but say nothing about it.
        _forget(session)
        return None

    dropped = await carts.mark_abandoned(restaurant_id, diner_wa_id)
    _forget(session)

    from app.core.observability import IDLE_RESETS

    IDLE_RESETS.labels(had_cart=str(had_cart).lower()).inc()
    log.info(
        "forgot an idle order for restaurant %s: %d lines dropped",
        restaurant_id,
        len(dropped),
    )
    return describe(dropped)
