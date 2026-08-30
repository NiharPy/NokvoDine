"""Asking every courier at once, and choosing between the answers.

⚠️ THE DEADLINE IS THE WHOLE OPTIMISATION.

A fan-out is only as fast as its slowest member unless something stops waiting.
A diner is on the other end of this — it runs inside a WhatsApp turn — so every
courier gets the same budget and one that misses it is **unavailable for this
order**, not a reason to keep everyone waiting. `asyncio.gather` with a
per-courier `wait_for`: total latency is the budget, not the sum, and not the
worst case.

The cheap filters run before the expensive one, in this order:

    1. disabled / circuit open      registry, no call at all
    2. covers()                     local, no call at all
    3. quote()                      one call, in parallel, deadlined

Which means a courier that does not serve the city, or that failed its last
three requests, costs nothing to skip — and on the common path the whole
decision is one round trip wide rather than N deep.

⚠️ NO DATABASE WRITES IN THIS MODULE. It reads accounts through the registry
and returns a decision; `app/delivery/dispatcher.py` writes the `deliveries`
row. Keeping the choosing separate from the recording is what lets the fan-out
be exercised against `FakeCourier` with no session at all.
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from datetime import datetime

from sqlalchemy.ext.asyncio import AsyncSession

from app.delivery import registry
from app.delivery.base import Address, Courier, CourierError, Coverage, Quote
from app.delivery.reliability import Record
from app.delivery.router import Candidate, Costs, choose
from app.models.delivery import CourierAccount, CourierProvider, CourierStat

log = logging.getLogger("nokvo.delivery.dispatch")

#: How long the whole fan-out may take. A diner is waiting inside a WhatsApp
#: turn, and past a couple of seconds the honest thing is to stop asking and
#: charge the flat fee. Deliberately shorter than any single provider's own
#: timeout — this is our budget, not theirs.
QUOTE_DEADLINE_SECONDS = 2.0


@dataclass(frozen=True, slots=True)
class Selection:
    """What the fan-out concluded.

    `winner` is None when nobody could carry it — every courier busy, none
    covering the address, or the deadline eating them all. NOT AN ERROR: the
    caller falls back to the flat delivery fee and the order goes through.
    """

    winner: Candidate | None = None
    account: CourierAccount | None = None
    courier: Courier | None = None
    decision: dict = field(default_factory=dict)

    @property
    def found(self) -> bool:
        return self.winner is not None


async def _quote_one(
    account: CourierAccount,
    courier: Courier,
    pickup: Address,
    dropoff: Address,
    *,
    pickup_ready_at: datetime,
    order_value_paise: int,
) -> tuple[CourierAccount, Courier, Quote] | None:
    """One courier's answer, or None for every way of not getting one.

    A REFUSAL AND A FAILURE ARE DIFFERENT, and only one of them counts against
    the courier. `quote()` returning None means "nobody free" — a normal
    Tuesday, and not evidence of anything. A `CourierError` or a timeout is a
    failure, and feeds the circuit breaker.
    """
    try:
        quote = await asyncio.wait_for(
            courier.quote(
                pickup,
                dropoff,
                pickup_ready_at=pickup_ready_at,
                order_value_paise=order_value_paise,
            ),
            timeout=QUOTE_DEADLINE_SECONDS,
        )
    except TimeoutError:
        log.info("courier %s missed the quote deadline", courier.name)
        registry.record_failure(account)
        return None
    except CourierError as exc:
        log.info("courier %s refused to quote: %s", courier.name, exc)
        registry.record_failure(account)
        return None
    except Exception:  # noqa: BLE001 — one courier must not break the fan-out
        log.exception("courier %s raised while quoting", courier.name)
        registry.record_failure(account)
        return None

    registry.record_success(account)
    if quote is None:
        return None
    return account, courier, quote


async def _records_for(
    db: AsyncSession, restaurant_id: int
) -> dict[str, Record]:
    """One row per provider, not a scan of history.

    The whole reason `courier_stats` exists. Aggregating `deliveries` here would
    put a growing query on a path a diner is waiting on.
    """
    from sqlalchemy import select

    rows = (
        await db.execute(
            select(CourierStat).where(CourierStat.restaurant_id == restaurant_id)
        )
    ).scalars().all()

    return {
        row.provider.value: Record(
            booked=row.booked,
            delivered=row.delivered,
            cancelled=row.cancelled,
            failed=row.failed,
            pickup_eta_minutes_total=row.pickup_eta_minutes_total,
            pickup_eta_samples=row.pickup_eta_samples,
        )
        for row in rows
    }


def _configured_costs() -> Costs:
    """The two rupee figures, from settings.

    `router.py` stays pure and keeps its own round defaults; this is the one
    place a deployment's numbers are read, so a restaurant that decides a
    failed delivery costs it ₹400 changes one env var rather than a constant.
    """
    from app.core.config import settings

    return Costs(
        failure_paise=settings.delivery_failure_cost_paise,
        lateness_paise_per_minute=settings.delivery_lateness_paise_per_minute,
    )


async def select_courier(
    db: AsyncSession,
    restaurant_id: int,
    pickup: Address,
    dropoff: Address,
    *,
    pickup_ready_at: datetime,
    order_value_paise: int,
    costs: Costs | None = None,
) -> Selection:
    """Ask everyone who can serve this, and pick the cheapest expected cost.

    Returns an empty `Selection` rather than raising when nobody can carry it.
    Every caller treats that as "use the flat fee" — a courier API having a bad
    afternoon must not stop a restaurant taking orders, the same rule
    `app/chat/places.py` follows for Google.

    THE CALLER COMMITS. Circuit-breaker state is written to the account rows
    here but not committed, so the decision and its consequences land in one
    transaction with whatever the caller is doing.
    """
    available = await registry.couriers_for(db, restaurant_id)
    if not available:
        return Selection(decision={"considered": [], "chosen": None,
                                   "skipped": "no courier available"})

    # Coverage first, because it costs nothing. `unquotable` and `no` are both
    # "do not ask", but they are recorded separately: one means the address has
    # no coordinates and the other means this courier does not go there, and
    # only the first is fixable by geocoding.
    askable: list[tuple[CourierAccount, Courier]] = []
    skipped: list[dict] = []
    for account, courier in available:
        coverage = courier.covers(pickup, dropoff)
        if coverage is Coverage.yes:
            askable.append((account, courier))
        else:
            skipped.append({"provider": courier.name, "coverage": coverage.value})

    if not askable:
        return Selection(decision={"considered": [], "chosen": None,
                                   "skipped_coverage": skipped})

    answers = await asyncio.gather(
        *(
            _quote_one(
                account,
                courier,
                pickup,
                dropoff,
                pickup_ready_at=pickup_ready_at,
                order_value_paise=order_value_paise,
            )
            for account, courier in askable
        )
    )
    usable = [a for a in answers if a is not None]
    if not usable:
        return Selection(decision={"considered": [], "chosen": None,
                                   "skipped_coverage": skipped,
                                   "note": "every courier declined or timed out"})

    records = await _records_for(db, restaurant_id)
    winner, decision = choose(
        [q for _, _, q in usable], records, costs=costs or _configured_costs()
    )
    if skipped:
        decision["skipped_coverage"] = skipped

    if winner is None:  # pragma: no cover — `usable` is non-empty
        return Selection(decision=decision)

    account, courier, _ = next(
        entry for entry in usable if entry[2].provider == winner.provider
    )
    log.info(
        "restaurant %s: %s",
        restaurant_id,
        winner.reason,
    )
    return Selection(
        winner=winner, account=account, courier=courier, decision=decision
    )


def provider_of(name: str) -> CourierProvider | None:
    """A courier's `name` back to the enum the column is constrained on."""
    try:
        return CourierProvider(name)
    except ValueError:
        return None
