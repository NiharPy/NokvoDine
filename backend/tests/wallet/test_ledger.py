"""The ledger, and the cache that sits beside it.

⚠️ `delivery_wallets.balance_paise` IS A CACHE OF THE LEDGER. Both exist
because the debit happens on the courier booking path, and a SUM over a table
that grows with every delivery is a cost that grows with it — the argument
`courier_stats` makes for counters over a scan. The whole risk of that design
is the two drifting apart, so the first thing this file does is refuse to let
them.

⚠️ AND `kind` AND A SIGNED AMOUNT ARE FREE TO CONTRADICT EACH OTHER. A `topup`
of -50000 would type-check, pass review, and quietly drain a wallet. The sign
is asserted rather than trusted.
"""

from __future__ import annotations

import pytest

from app.models.wallet import (
    LOW_BALANCE_PAISE,
    MIN_TOPUP_PAISE,
    WalletEntry,
    WalletEntryKind,
)
from app.wallet import service


async def _agrees(db, wallet) -> bool:
    """The cache and the ledger, recomputed from scratch."""
    return wallet.balance_paise == await service.ledger_total(db, wallet.id)


# ------------------------------------------------------- the cache and the truth


async def test_the_balance_always_equals_the_sum_of_the_ledger(db, wallet):
    """The one invariant the two-table design stands on."""
    await service.credit(db, wallet, 50_000, payment_id="pay_1")
    await service.debit(db, wallet, 9_400)
    await service.credit(db, wallet, 20_000, payment_id="pay_2")
    await service.debit(db, wallet, 8_800)
    await service.adjust(db, wallet, -1_000, note="rounding correction")
    await db.commit()

    assert wallet.balance_paise == 50_000 - 9_400 + 20_000 - 8_800 - 1_000
    assert await _agrees(db, wallet)


async def test_every_entry_records_the_balance_it_produced(db, wallet):
    """`balance_after_paise` makes "what was the balance when this delivery was
    booked" answerable from one row instead of a replay — and a disagreement
    with the running sum is how a bug in the debit path announces itself."""
    from sqlalchemy import select

    await service.credit(db, wallet, 50_000, payment_id="pay_1")
    await service.debit(db, wallet, 9_400)
    await service.debit(db, wallet, 5_000)
    await db.commit()

    entries = (
        await db.execute(
            select(WalletEntry)
            .where(WalletEntry.wallet_id == wallet.id)
            .order_by(WalletEntry.id)
        )
    ).scalars().all()

    running = 0
    for entry in entries:
        running += entry.amount_paise
        assert entry.balance_after_paise == running
    assert running == wallet.balance_paise


# --------------------------------------------------------------------- signs


async def test_a_topup_must_be_positive(db, wallet):
    """⚠️ A NEGATIVE TOP-UP WOULD QUIETLY DRAIN A WALLET, and it is exactly the
    shape a sign error takes."""
    with pytest.raises(service.WalletError, match="positive"):
        await service.credit(db, wallet, -50_000)


async def test_a_debit_takes_a_positive_cost_and_stores_it_negative(db, funded):
    """Every caller has a cost in hand rather than a signed movement. Making
    them negate it is one more place to get a sign wrong."""
    entry = await service.debit(db, funded, 9_400)
    await db.commit()

    assert entry.amount_paise == -9_400
    assert entry.kind is WalletEntryKind.debit
    assert funded.balance_paise == MIN_TOPUP_PAISE - 9_400


async def test_a_debit_of_a_negative_cost_is_refused(db, funded):
    with pytest.raises(service.WalletError, match="positive cost"):
        await service.debit(db, funded, -100)


async def test_an_entry_that_moves_nothing_is_refused(db, wallet):
    with pytest.raises(service.WalletError):
        await service.credit(db, wallet, 0)


async def test_an_adjustment_may_point_either_way(db, funded):
    """The one kind allowed to — which is what makes it an adjustment."""
    await service.adjust(db, funded, -2_000, note="charged in error")
    await service.adjust(db, funded, 500, note="goodwill")
    await db.commit()

    assert funded.balance_paise == MIN_TOPUP_PAISE - 2_000 + 500
    assert await _agrees(db, funded)


async def test_an_adjustment_needs_a_reason(db, funded):
    """An unexplained adjustment is the row nobody can account for later."""
    with pytest.raises(service.WalletError, match="reason"):
        await service.adjust(db, funded, 1_000, note="   ")


# ------------------------------------------------------------------ overdraft


async def test_a_debit_is_allowed_to_overdraw(db, funded):
    """⚠️ THE ONE PLACE AN OVERDRAFT IS PERMITTED, and it is deliberate.

    By the time `debit` is called the courier is booked and the food is on a
    bike. Affordability was asked before `courier.book()`, against the QUOTED
    fee, and §51 records that the booked price can come back higher. Refusing
    here would mean un-booking through a cancel call that can itself fail, or
    losing the record of a charge that really happened.
    """
    await service.debit(db, funded, MIN_TOPUP_PAISE + 4_000)
    await db.commit()

    assert funded.balance_paise == -4_000
    assert await _agrees(db, funded)


async def test_an_overdrawn_wallet_covers_nothing(db, funded):
    """Which is what bounds the overdraft to a single delivery."""
    await service.debit(db, funded, MIN_TOPUP_PAISE + 4_000)
    await db.commit()

    assert funded.covers(0) is False
    assert funded.covers(1) is False


async def test_a_balance_of_exactly_the_quote_is_enough(db, wallet):
    await service.credit(db, wallet, 9_400, payment_id="pay_x")
    await db.commit()

    assert wallet.covers(9_400) is True
    assert wallet.covers(9_401) is False


# ------------------------------------------------------- the rollout guard


async def test_a_restaurant_with_no_wallet_may_still_dispatch(db, restaurant):
    """⚠️ THE LINE THAT STOPS THIS FEATURE SWITCHING OFF DELIVERY PLATFORM-WIDE.

    `self_delivery` defaults to false, so on the day this ships every
    restaurant is nominally on courier delivery and none of them has a wallet.
    No wallet means not on the prepaid model, not a zero balance.
    """
    assert await service.wallet_for(db, restaurant.id) is None
    assert await service.can_dispatch(db, restaurant.id, 9_400) is True


async def test_an_empty_wallet_is_not_the_same_as_no_wallet(db, wallet):
    assert await service.wallet_for(db, wallet.restaurant_id) is not None
    assert await service.can_dispatch(db, wallet.restaurant_id, 9_400) is False


async def test_opening_a_wallet_twice_returns_the_same_one(db, restaurant):
    first = await service.open_wallet(db, restaurant.id)
    second = await service.open_wallet(db, restaurant.id)
    await db.commit()

    assert first.id == second.id


# ------------------------------------------------------------ the low-water mark


async def test_a_topup_clears_the_low_balance_warning(db, funded):
    """⚠️ WITHOUT THIS A WALLET WARNS ONCE AND NEVER AGAIN, however many times
    it is topped up and spent back down. The reset `orders.sla_warned_at`
    needs, for the same reason."""
    from datetime import UTC, datetime

    await service.debit(db, funded, MIN_TOPUP_PAISE - 1_000)
    funded.low_balance_warned_at = datetime.now(UTC)
    await db.commit()
    assert funded.low() is True

    await service.credit(db, funded, MIN_TOPUP_PAISE, payment_id="pay_again")
    await db.commit()

    assert funded.low_balance_warned_at is None
    assert funded.low() is False


async def test_a_topup_that_does_not_clear_the_threshold_keeps_the_warning(
    db, funded
):
    """A ₹20 top-up on an empty wallet has not fixed anything, and pretending
    it did would mean the next warning never fires."""
    from datetime import UTC, datetime

    await service.debit(db, funded, MIN_TOPUP_PAISE)
    warned = datetime.now(UTC)
    funded.low_balance_warned_at = warned
    await db.commit()

    await service.credit(db, funded, 2_000, payment_id="pay_small")
    await db.commit()

    assert funded.balance_paise < LOW_BALANCE_PAISE
    assert funded.low_balance_warned_at == warned


# ---------------------------------------------------------------- idempotency


async def test_the_same_payment_cannot_be_credited_twice(db, wallet):
    """⚠️ RAZORPAY RETRIES A WEBHOOK UNTIL IT GETS A FAST 2XX, so a redelivered
    `payment.captured` is the normal case rather than an attack — and crediting
    twice is real money."""
    from sqlalchemy.exc import IntegrityError

    await service.credit(db, wallet, 50_000, payment_id="pay_SAME")
    await db.commit()

    with pytest.raises(IntegrityError):
        await service.credit(db, wallet, 50_000, payment_id="pay_SAME")
        await db.commit()


async def test_many_debits_carry_no_payment_id_and_do_not_collide(db, funded):
    """The unique constraint is plain rather than partial: both Postgres and
    SQLite treat NULLs as distinct, so thousands of debits coexist."""
    for _ in range(5):
        await service.debit(db, funded, 1_000)
    await db.commit()

    assert funded.balance_paise == MIN_TOPUP_PAISE - 5_000
    assert await _agrees(db, funded)
