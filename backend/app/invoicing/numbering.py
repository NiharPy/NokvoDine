"""The consecutive serial number a tax invoice carries.

Rule 46(b): a consecutive serial number, unique within a financial year, for
one supplier. Three consequences that an autoincrement primary key does not
give, and each is load-bearing:

    RESTARTS AT 1 each financial year       India's runs 1 April to 31 March
    PER SUPPLIER, not per platform          each restaurant has its own series
    NO GAPS                                 a missing number is a defect

⚠️ THE GAP RULE IS WHY THIS IS NOT `max(number) + 1` AND HOPE. Two orders
completing at once would read the same maximum and try to write the same
number. `uq_invoice_series` refuses the second, and the caller retries — so the
loser takes the next number rather than skipping one. Allocation is therefore a
LOOP, and the loop is the correctness argument, not a defensive flourish.
"""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import Invoice

#: How many times a losing writer retries before giving up. Contention here is
#: two completions in the same instant on one restaurant; five is far past what
#: that can produce, and an unbounded loop under a real fault would spin.
MAX_ATTEMPTS = 5


def financial_year(moment: datetime | None = None) -> str:
    """"2026-27" for anything from 1 April 2026 to 31 March 2027.

    ⚠️ INDIA'S FINANCIAL YEAR, NOT THE CALENDAR YEAR, and the boundary is the
    thing to get right: an invoice issued on 31 March belongs to the year that
    is ending, one issued the next day starts a new series at 1.
    """
    when = moment or datetime.now(UTC)
    start = when.year if when.month >= 4 else when.year - 1
    return f"{start}-{str(start + 1)[-2:]}"


async def next_number(
    db: AsyncSession, restaurant_id: int, year: str
) -> int:
    """The next serial for this supplier in this year.

    Read inside the caller's transaction, and only ever a PROPOSAL — the unique
    constraint is what decides. `app/invoicing/service.py` holds the retry.
    """
    highest = await db.scalar(
        select(func.max(Invoice.number)).where(
            Invoice.restaurant_id == restaurant_id,
            Invoice.financial_year == year,
        )
    )
    return (highest or 0) + 1
