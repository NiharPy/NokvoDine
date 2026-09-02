"""A ceiling on what a day may cost, as distinct from how fast it may arrive.

⚠️ A RATE LIMIT DOES NOT BOUND A BILL. `/api/chat` is unauthenticated by design
— README §31: requiring a session made a stranger's first message fail on the
one surface built for strangers — and every call spends real Azure tokens. The
existing limits are 20 per client per minute and 600 globally per hour. Both are
rate limits, and 600 model calls an hour, sustained, is a perfectly ordinary
looking traffic graph attached to an invoice nobody authorised.

So this counts TOKENS over a day, not requests over a window. The failure mode
being defended is a bill, and only a spend cap bounds a bill.

⚠️ IT READS `llm_calls`, WHICH ALREADY EXISTS. §66 records every call's prompt
and completion tokens for exactly this kind of question, so the cap needs no new
table and cannot disagree with the accounting — it IS the accounting.

⚠️ CACHED, BECAUSE THIS RUNS ON THE BUSIEST UNAUTHENTICATED PATH. A `SUM()` per
request would make the defence more expensive than the attack. The count is
refreshed at most once a minute; the worst case is one minute of overrun on a
daily budget, which is not worth a query per request to avoid.
"""

from __future__ import annotations

import logging
import time
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.config import settings
from app.models import LLMCall

log = logging.getLogger("nokvo.limits")

#: How stale the cached total may be. See the module docstring.
REFRESH_SECONDS = 60.0

_cached: tuple[float, int] = (0.0, 0)


def _reset() -> None:
    """Test seam."""
    global _cached
    _cached = (0.0, 0)


async def tokens_today(db: AsyncSession, *, now: datetime | None = None) -> int:
    """Tokens billed in the last 24 hours, cached.

    A rolling window rather than a calendar day: a midnight reset would give an
    attacker a fresh budget at a predictable moment, and the point is to bound
    spend, not to bound it per timezone.
    """
    global _cached
    stamped, value = _cached
    if time.monotonic() - stamped < REFRESH_SECONDS:
        return value

    since = (now or datetime.now(UTC)) - timedelta(days=1)
    total = await db.scalar(
        select(
            func.coalesce(func.sum(LLMCall.prompt_tokens), 0)
            + func.coalesce(func.sum(LLMCall.completion_tokens), 0)
        ).where(LLMCall.created_at >= since)
    )
    _cached = (time.monotonic(), int(total or 0))
    return _cached[1]


async def within_daily_budget(db: AsyncSession) -> bool:
    """Whether another model call may be made at all.

    ⚠️ FAILS OPEN. If the count cannot be read, the call proceeds: a database
    hiccup must not silence every diner conversation on the platform to protect
    a budget that is nowhere near its ceiling on an ordinary day. The cap exists
    for a runaway, and a runaway lasts long enough for one failed read not to
    matter.
    """
    cap = settings.llm_daily_token_cap
    if cap <= 0:
        return True
    try:
        used = await tokens_today(db)
    except Exception:  # noqa: BLE001 — see the docstring
        log.exception("could not read the daily token total; allowing the call")
        return True

    if used < cap:
        return True

    log.error(
        "DAILY TOKEN CAP REACHED: %s of %s in 24h. Model calls are refused "
        "until the rolling window clears. Raise LLM_DAILY_TOKEN_CAP if this is "
        "legitimate traffic.",
        f"{used:,}", f"{cap:,}",
    )
    return False
