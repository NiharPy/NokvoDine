"""Pidge wallet balance mirroring and refill alerts.

A restaurant-owned Pidge account is not NOKVO money. The columns on
``courier_accounts`` are a read model of the provider wallet when Pidge exposes
one, and a failure marker when it does not.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core.config import settings
from app.core.money import rupees
from app.core.observability import beat, capture_loop_error, register_loop
from app.delivery import registry
from app.delivery.pidge import Pidge
from app.messaging.mailer import Mailer, build_mailer
from app.models import Restaurant
from app.models.delivery import CourierAccount, CourierProvider

log = logging.getLogger("nokvo.delivery.wallet")

LOW_PIDGE_BALANCE_PAISE = 10_000
LOCK_NAMESPACE = 0x4E4B5305
IDLE_SECONDS = 300.0
BATCH = 20


def _now() -> datetime:
    return datetime.now(UTC)


def _console_url() -> str:
    base = (settings.public_base_url or "").strip().rstrip("/")
    return f"{base}/delivery" if base else "the NOKVO Dine delivery console"


def compose_refill_alert(
    restaurant: Restaurant, *, balance_paise: int | None, topup_url: str | None
) -> tuple[str, str]:
    subject = f"Refill the Pidge wallet for {restaurant.name}"
    greeting = (
        f"Hello {restaurant.support_name}," if restaurant.support_name else "Hello,"
    )

    if balance_paise is None:
        balance_line = (
            "Pidge refused a delivery booking because this account's wallet "
            "does not have enough funds."
        )
    else:
        balance_line = (
            f"The Pidge wallet balance for {restaurant.name} is "
            f"{rupees(balance_paise)}, which is below the "
            f"{rupees(LOW_PIDGE_BALANCE_PAISE)} "
            "refill alert level."
        )

    topup_line = (
        f"Top up the wallet here: {topup_url}\n\n"
        if topup_url
        else "Top up the wallet in the Pidge dashboard.\n\n"
    )
    body = (
        f"{greeting}\n\n"
        f"{balance_line}\n\n"
        f"{topup_line}"
        f"After topping up, open {_console_url()} and use the Pidge wallet check.\n\n"
        "— NOKVO Dine"
    )
    return subject, body


async def send_refill_alert(
    restaurant: Restaurant,
    *,
    balance_paise: int | None,
    mailer: Mailer | None = None,
) -> bool:
    address = (restaurant.support_email or "").strip()
    if not address:
        return False

    subject, body = compose_refill_alert(
        restaurant, balance_paise=balance_paise, topup_url=settings.pidge_topup_url
    )
    sender = mailer or build_mailer()
    try:
        return await sender.send(to=address, subject=subject, plain_text=body)
    except Exception:  # noqa: BLE001 - mail must not break delivery state updates
        log.exception("pidge wallet refill alert failed for restaurant %s", restaurant.id)
        return False


async def sync_account(
    db: AsyncSession,
    account: CourierAccount,
    restaurant: Restaurant,
    *,
    mailer: Mailer | None = None,
) -> bool:
    """Refresh one Pidge account and send a refill alert if needed.

    Returns True when a provider balance was read and stored. False means the
    provider balance remains unknown, which is still a supported state.
    """
    if account.provider is not CourierProvider.pidge:
        return False

    now = _now()
    synced = False
    balance = account.balance_paise
    courier = registry.build_courier(account)
    if isinstance(courier, Pidge):
        try:
            fresh = await courier.wallet_balance(settings.pidge_wallet_balance_path)
        except Exception as exc:  # noqa: BLE001 - provider sync must degrade
            account.last_error = str(exc)[:500]
            log.info(
                "could not sync pidge wallet for restaurant %s: %s",
                restaurant.id,
                type(exc).__name__,
            )
        else:
            registry.persist_credentials(account, courier)
            if fresh is not None:
                account.balance_paise = fresh
                account.balance_checked_at = now
                account.last_error = None
                balance = fresh
                synced = True

    low_by_balance = balance is not None and balance < LOW_PIDGE_BALANCE_PAISE
    low_by_refusal = balance is None and account.funds_exhausted_at is not None

    if balance is not None and balance >= LOW_PIDGE_BALANCE_PAISE:
        account.funds_warned_at = None
        account.funds_exhausted_at = None
        return synced

    if (low_by_balance or low_by_refusal) and account.funds_warned_at is None:
        sent = await send_refill_alert(restaurant, balance_paise=balance, mailer=mailer)
        if sent:
            account.funds_warned_at = now

    return synced


class PidgeWalletMonitor:
    """Keeps restaurant-owned Pidge wallet state fresh enough to act on."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        idle_seconds: float = IDLE_SECONDS,
        batch_size: int = BATCH,
        mailer: Mailer | None = None,
    ) -> None:
        self._sessions = session_factory
        self._idle = idle_seconds
        self._batch = batch_size
        self._mailer = mailer
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self.synced_count = 0

    async def start(self) -> None:
        self._stopping.clear()
        register_loop("pidge_wallet_monitor", self._idle)
        self._task = asyncio.create_task(self._run(), name="pidge-wallet-monitor")

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        log.info("pidge wallet monitor stopped: %d synced", self.synced_count)

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                result = await self.drain_once()
                self.synced_count += result["synced"]
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                log.exception("pidge wallet monitor tick failed")
                capture_loop_error("pidge_wallet_monitor", exc)
            finally:
                beat("pidge_wallet_monitor")

            await asyncio.sleep(self._idle)

    async def _owns(self, db: AsyncSession) -> bool:
        from sqlalchemy import text

        if db.bind is None or db.bind.dialect.name != "postgresql":
            return True
        got = await db.execute(
            text("SELECT pg_try_advisory_xact_lock(:ns, 0)"), {"ns": LOCK_NAMESPACE}
        )
        return bool(got.scalar())

    async def drain_once(self) -> dict[str, int]:
        synced = checked = 0
        async with self._sessions() as db:
            if not await self._owns(db):
                return {"checked": 0, "synced": 0}

            rows = (
                await db.execute(
                    select(CourierAccount, Restaurant)
                    .join(Restaurant, Restaurant.id == CourierAccount.restaurant_id)
                    .where(
                        CourierAccount.provider == CourierProvider.pidge,
                        CourierAccount.enabled.is_(True),
                    )
                    .order_by(CourierAccount.balance_checked_at.asc().nullsfirst())
                    .limit(self._batch)
                )
            ).all()

            for account, restaurant in rows:
                checked += 1
                if await sync_account(db, account, restaurant, mailer=self._mailer):
                    synced += 1

            await db.commit()

        return {"checked": checked, "synced": synced}
