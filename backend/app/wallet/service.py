"""Moving money in and out of a delivery wallet.

⚠️ THE ONLY PLACE `balance_paise` IS WRITTEN. It is a cache of
`SUM(delivery_wallet_entries.amount_paise)`, and a cache with two writers is a
cache that drifts. Every function here appends an entry and updates the balance
in the same statement pair, in the caller's transaction.

⚠️ NOTHING HERE COMMITS. Each of these runs inside somebody else's unit of
work — a courier booking, a webhook, an admin PATCH — and a commit in the
middle of one would split the money from the thing it paid for. The same rule
`app/orders/service.py:_queue_delivery` follows.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.wallet import (
    CREDITS,
    DEBITS,
    LOW_BALANCE_PAISE,
    DeliveryWallet,
    WalletEntry,
    WalletEntryKind,
)

log = logging.getLogger("nokvo.wallet")


def _now() -> datetime:
    return datetime.now(UTC)


class WalletError(Exception):
    """Something a caller has to be told, in words somebody can act on."""


class InsufficientBalance(WalletError):
    def __init__(self, needed_paise: int, balance_paise: int) -> None:
        self.needed_paise = needed_paise
        self.balance_paise = balance_paise
        super().__init__(
            f"needs {needed_paise} paise, wallet holds {balance_paise}"
        )


async def wallet_for(
    db: AsyncSession, restaurant_id: int
) -> DeliveryWallet | None:
    """This restaurant's wallet, or None if it has never had one.

    ⚠️ None IS A MEANINGFUL ANSWER AND MUST NOT BE COERCED TO A ZERO BALANCE.
    No wallet means this restaurant is not on the prepaid model at all and
    dispatches exactly as it did before the wallet existed. A zero balance means
    it IS on the model and has run out. Collapsing the two would switch off
    courier delivery for every restaurant on the platform the day this shipped —
    see `app/models/wallet.py`.
    """
    return (
        await db.execute(
            select(DeliveryWallet).where(
                DeliveryWallet.restaurant_id == restaurant_id
            )
        )
    ).scalars().first()


async def open_wallet(db: AsyncSession, restaurant_id: int) -> DeliveryWallet:
    """Put a restaurant onto the prepaid model. Idempotent.

    Opening a wallet is what commits a restaurant to prepaying for couriers, so
    it is a deliberate staff action rather than something that happens on the
    first top-up — a restaurant should not discover it is on a new billing model
    because somebody clicked pay.
    """
    existing = await wallet_for(db, restaurant_id)
    if existing is not None:
        return existing

    wallet = DeliveryWallet(restaurant_id=restaurant_id, balance_paise=0)
    db.add(wallet)
    await db.flush()
    log.info("delivery wallet opened for restaurant %s", restaurant_id)
    return wallet


async def _append(
    db: AsyncSession,
    wallet: DeliveryWallet,
    *,
    kind: WalletEntryKind,
    amount_paise: int,
    delivery_id: int | None = None,
    payment_id: str | None = None,
    note: str | None = None,
) -> WalletEntry:
    """Append one entry and move the balance. The only writer of either.

    ⚠️ THE SIGN IS ASSERTED, NOT TRUSTED. `kind` and a signed amount are free
    to contradict each other — a `topup` of -50000 would type-check, pass
    review, and quietly drain a wallet. `CREDITS` and `DEBITS` say which way
    each kind must point and this refuses anything else.
    """
    if kind in CREDITS and amount_paise <= 0:
        raise WalletError(f"a {kind.value} must be positive, got {amount_paise}")
    if kind in DEBITS and amount_paise >= 0:
        raise WalletError(f"a {kind.value} must be negative, got {amount_paise}")
    if amount_paise == 0:
        raise WalletError("an entry that moves nothing is not an entry")

    wallet.balance_paise += amount_paise
    wallet.updated_at = _now()

    entry = WalletEntry(
        wallet_id=wallet.id,
        restaurant_id=wallet.restaurant_id,
        kind=kind,
        amount_paise=amount_paise,
        balance_after_paise=wallet.balance_paise,
        delivery_id=delivery_id,
        payment_id=payment_id,
        note=note,
    )
    db.add(entry)
    await db.flush()
    return entry


async def credit(
    db: AsyncSession,
    wallet: DeliveryWallet,
    amount_paise: int,
    *,
    kind: WalletEntryKind = WalletEntryKind.topup,
    payment_id: str | None = None,
    note: str | None = None,
) -> WalletEntry:
    """Money in.

    ⚠️ CLEARS THE LOW-BALANCE WARNING. Without this a wallet warned once at
    ₹140 would never warn again, however many times it was topped up and spent
    back down — the same reset `orders.sla_warned_at` needs and for the same
    reason.
    """
    entry = await _append(
        db, wallet, kind=kind, amount_paise=amount_paise,
        payment_id=payment_id, note=note,
    )
    if wallet.balance_paise >= LOW_BALANCE_PAISE:
        wallet.low_balance_warned_at = None
    return entry


async def debit(
    db: AsyncSession,
    wallet: DeliveryWallet,
    amount_paise: int,
    *,
    delivery_id: int | None = None,
    note: str | None = None,
) -> WalletEntry:
    """Money out, for a courier that has already been booked.

    Takes a POSITIVE amount and stores it negative, because every caller has a
    cost in hand rather than a signed movement, and making them negate it is
    one more place to get a sign wrong.

    ⚠️ THIS DOES NOT REFUSE AN OVERDRAFT, DELIBERATELY, AND IT IS THE ONLY
    PLACE THAT DOES NOT. By the time it is called the courier is booked and the
    food is on a bike. The affordability question was asked before
    `courier.book()` — against the QUOTED fee — and §51 records that the booked
    price can come back higher. Refusing here would mean either un-booking
    through a cancel call that can itself fail, or losing the record of a charge
    that really happened.

    So the wallet goes negative by that variance, visibly, and the console says
    so. Bounded by one delivery, because `covers()` refuses the next one.
    """
    if amount_paise <= 0:
        raise WalletError(f"a debit needs a positive cost, got {amount_paise}")

    entry = await _append(
        db, wallet, kind=WalletEntryKind.debit, amount_paise=-amount_paise,
        delivery_id=delivery_id, note=note,
    )
    if wallet.balance_paise < 0:
        log.warning(
            "restaurant %s wallet overdrawn to %s paise on delivery %s",
            wallet.restaurant_id, wallet.balance_paise, delivery_id,
        )
    return entry


async def refund(
    db: AsyncSession,
    wallet: DeliveryWallet,
    amount_paise: int,
    *,
    delivery_id: int | None = None,
    note: str | None = None,
) -> WalletEntry:
    """Give back what was charged for a delivery that should not have been."""
    if amount_paise <= 0:
        raise WalletError(f"a refund needs a positive amount, got {amount_paise}")
    return await credit(
        db, wallet, amount_paise, kind=WalletEntryKind.refund, note=note,
    )


async def adjust(
    db: AsyncSession,
    wallet: DeliveryWallet,
    amount_paise: int,
    *,
    note: str,
) -> WalletEntry:
    """A human changing the number, in either direction.

    The one kind allowed to point either way — which is what makes it an
    adjustment rather than a top-up or a refund. `note` is REQUIRED: an
    unexplained adjustment is the row nobody can account for later.
    """
    if not note.strip():
        raise WalletError("an adjustment needs a reason")
    entry = await _append(
        db, wallet, kind=WalletEntryKind.adjustment,
        amount_paise=amount_paise, note=note.strip(),
    )
    if wallet.balance_paise >= LOW_BALANCE_PAISE:
        wallet.low_balance_warned_at = None
    return entry


async def can_dispatch(
    db: AsyncSession, restaurant_id: int, cost_paise: int = 0
) -> bool:
    """Whether a courier may be booked for this restaurant right now.

    ⚠️ TRUE WHEN THERE IS NO WALLET. That restaurant is not on the prepaid model
    and dispatches as it always has. This one line is what stops the feature
    from switching off delivery platform-wide on the day it ships.
    """
    wallet = await wallet_for(db, restaurant_id)
    if wallet is None:
        return True
    return wallet.covers(cost_paise)


async def low_and_unwarned(
    db: AsyncSession, *, limit: int = 20
) -> list[DeliveryWallet]:
    """Wallets running out that nobody has been told about yet.

    ⚠️ THE STAMP MEANS "WARNED", NOT "WENT LOW". `low_balance_warned_at` is set
    by whoever actually sends the message, so a send that failed is retried on
    the next tick rather than silently counted as done — and `credit` clears it,
    so a wallet topped up and spent back down warns again.

    Deliberately narrow: only wallets that exist (a restaurant not on the
    prepaid model has nothing to warn about) and only those below the
    threshold. A wallet already overdrawn is included — it is the most urgent
    case, not an excluded one.
    """
    return list(
        (
            await db.execute(
                select(DeliveryWallet)
                .where(
                    DeliveryWallet.balance_paise < LOW_BALANCE_PAISE,
                    DeliveryWallet.low_balance_warned_at.is_(None),
                )
                .order_by(DeliveryWallet.balance_paise)
                .limit(limit)
            )
        )
        .scalars()
        .all()
    )


def mark_warned(wallet: DeliveryWallet) -> None:
    """Record that the restaurant has been told. Once per dip."""
    wallet.low_balance_warned_at = _now()


async def ledger_total(db: AsyncSession, wallet_id: int) -> int:
    """The balance as the LEDGER has it, recomputed from scratch.

    Exists for the tests and for anybody reconciling by hand. Nothing on a hot
    path calls it — that is the entire reason `balance_paise` is a column.
    """
    total = (
        await db.execute(
            select(func.coalesce(func.sum(WalletEntry.amount_paise), 0)).where(
                WalletEntry.wallet_id == wallet_id
            )
        )
    ).scalar_one()
    return int(total)
