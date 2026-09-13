"""The loop that actually collects the money.

⚠️ PayU DOES NOT DEBIT FOR US, AND THAT IS THE WHOLE REASON THIS EXISTS. Razorpay
Subscriptions ran its own timetable and told us afterwards, which is why
`BillingReconciler` was named in two docstrings for months and never written —
there was nothing for it to do but chase stragglers. PayU's standing-instruction
model is the opposite: nothing happens unless we ask, twice, in the right order,
with at least 48 hours between the asking. A subscription with no runner behind
it collects exactly one payment — the consent transaction — and then silently
nothing, for the length of the term.

THE FIVE PASSES, AND WHY THEY ARE SEPARATE

    chase     a mandate the owner approved after closing the browser
    schedule  a cycle has come due; open a charge row for it
    notify    pre_debit_SI, at least 48h ahead and at most 30 days
    debit     si_transaction, once the notice has aged
    settle    ask again about a verdict PayU had not reached

Each one moves rows into the next one's inbox and nothing does two steps at
once, so a crash between any two leaves a row in a state the next tick
understands. A single "process this subscription" function would have to be
re-entrant across a network call it might have already made.

⚠️ THE ADVISORY LOCK IS AN OPTIMISATION; THE CONSTRAINTS ARE THE CORRECTNESS
ARGUMENT. Two replicas holding one lock is the ordinary case, but a manual
backfill, a `drain_once()` in a shell, or a lock released early by a rolled-back
transaction all bypass it. What actually prevents a double debit is
`uq_charge_live` — at most one live charge row per cycle — and the claim-by-UPDATE
below. This is `app/cart/idempotency.py`'s lesson: two workers both pass a
check-then-act, exactly one wins an INSERT.

⚠️ AND NOTHING HERE EVER WRITES `accepts_orders = False`. A failed charge sets
`past_due` and logs loudly. §71.6, and `app/billing/golive.py` explains why that
survived the hard gate §124 added in the other direction.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.billing import payu, schedule, service
from app.core.db import as_utc
from app.core.observability import beat, capture_loop_error, register_loop
from app.models import (
    ChargeStatus,
    Subscription,
    SubscriptionCharge,
    SubscriptionStatus,
)
from app.models.plan import BY_CODE, MONTHLY_PAISE

log = logging.getLogger("nokvo.billing.reconciler")

#: The tenth advisory-lock namespace. `0x4E4B5306` is the onboarding
#: reconciler's; `0x4E4B5305` is double-booked by the catalog syncer and the
#: Pidge wallet monitor, which is a pre-existing collision and not one to copy.
LOCK_NAMESPACE = 0x4E4B5307

#: ⚠️ THE SLOWEST LOOP IN THE SYSTEM, DELIBERATELY. A debit is scheduled days
#: ahead behind a 48-hour notice, so nothing here is urgent to the minute, and a
#: loop that wakes every few seconds to find nothing is pure cost — the SLA
#: sweeper's reasoning about how often "check for a condition" needs to run.
#: Fifteen minutes also means a debit deferred by NPCI's quiet window lands
#: within fifteen minutes of it closing.
IDLE_SECONDS = 900.0
BATCH = 20


class BillingReconciler:
    """Collects what PayU will not collect on its own."""

    def __init__(
        self,
        session_factory: async_sessionmaker[AsyncSession],
        *,
        idle_seconds: float = IDLE_SECONDS,
        batch_size: int = BATCH,
    ) -> None:
        self._sessions = session_factory
        self._idle = idle_seconds
        self._batch = batch_size
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self.captured_count = 0

    async def start(self) -> None:
        self._stopping.clear()
        # Declared BEFORE the task exists, so a loop that dies on its first
        # tick is a STALE heartbeat rather than an absent metric — an alert
        # cannot fire on a series that was never created.
        register_loop("billing_reconciler", self._idle)
        self._task = asyncio.create_task(self._run(), name="billing-reconciler")

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        log.info("billing reconciler stopped: %d captured", self.captured_count)

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.drain_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — outlive any error
                log.exception("billing reconciler tick failed")
                capture_loop_error("billing_reconciler", exc)
            finally:
                # ⚠️ `finally`, SO A TICK THAT RAISED STILL COUNTS AS ALIVE. The
                # heartbeat answers "is this loop running", not "is it
                # succeeding" — `nokvo_loop_errors_total` is what says it is
                # unhappy.
                beat("billing_reconciler")

            await asyncio.sleep(self._idle)

    async def _owns(self, db: AsyncSession) -> bool:
        from sqlalchemy import text

        if db.bind is None or db.bind.dialect.name != "postgresql":
            return True
        got = await db.execute(
            text("SELECT pg_try_advisory_xact_lock(:ns, 0)"),
            {"ns": LOCK_NAMESPACE},
        )
        return bool(got.scalar())

    async def drain_once(self) -> dict:
        """One pass. Public so a test can drive it without starting the loop."""
        counts = {
            "chased": 0,
            "scheduled": 0,
            "notified": 0,
            "debited": 0,
            "settled": 0,
        }

        if not payu.configured():
            # ⚠️ NOT AN ERROR, AND NOT A REASON NOT TO RUN. A deployment with no
            # PayU credentials has no subscriptions to collect; saying so once
            # per tick at DEBUG is the right volume for a supported state. The
            # loop still starts, so a deployment that gains credentials later
            # begins billing without a restart.
            log.debug("billing reconciler: PayU is not configured; nothing to do")
            return counts

        async with self._sessions() as db:
            if not await self._owns(db):
                return counts

            counts["chased"] = await self._chase_mandates(db)
            counts["scheduled"] = await self._schedule_due(db)
            counts["notified"] = await self._notify_due(db)
            counts["debited"] = await self._debit_due(db)
            counts["settled"] = await self._settle_pending(db)

        return counts

    # ------------------------------------------------------------- 1. chase

    async def _chase_mandates(self, db: AsyncSession) -> int:
        """Mandates approved after the browser closed.

        ⚠️ ON THE CRITICAL PATH SINCE §124, NOT A TIDY-UP. Under the old design
        a stuck `pending_mandate` was a restaurant trading while we waited. Under
        the hard gate it is a DARK KITCHEN, so this pass is the difference
        between "the owner approved it on their phone and the console caught up"
        and "the owner approved it and nothing ever happened".
        """
        cutoff = datetime.now(UTC) - schedule.MANDATE_CHASE_AFTER
        rows = (
            await db.scalars(
                select(Subscription)
                .where(
                    Subscription.status == SubscriptionStatus.pending_mandate,
                    Subscription.mandate_txnid.is_not(None),
                    Subscription.created_at <= cutoff,
                )
                .order_by(Subscription.last_checked_at.asc().nulls_first())
                .limit(self._batch)
            )
        ).all()

        chased = 0
        for row in rows:
            try:
                body = await payu.verify_payment(row.mandate_txnid)
            except payu.PayUError as exc:
                log.warning(
                    "billing: could not verify mandate for restaurant %s: %s",
                    row.restaurant_id,
                    exc,
                )
                row.last_checked_at = datetime.now(UTC)
                await db.commit()
                continue

            found = payu.read_transaction(body, row.mandate_txnid)
            if found is None:
                # PayU has never heard of it — the owner never reached checkout.
                row.last_checked_at = datetime.now(UTC)
                await db.commit()
                continue

            # ⚠️ THROUGH THE SAME STATE MACHINE AS THE WEBHOOK. A second way of
            # applying a verdict is a second set of rules to keep in step, and
            # this one would be the one nobody tested.
            await service.apply_response(db, {**found, "txnid": row.mandate_txnid})
            chased += 1

        return chased

    # ---------------------------------------------------------- 2. schedule

    async def _schedule_due(self, db: AsyncSession) -> int:
        """Open a charge row for every cycle that has come due."""
        horizon = datetime.now(UTC).date() + schedule.PRE_DEBIT_MAX
        rows = (
            await db.scalars(
                select(Subscription)
                .where(
                    Subscription.status.in_(
                        (SubscriptionStatus.active, SubscriptionStatus.past_due)
                    ),
                    Subscription.next_debit_on.is_not(None),
                    Subscription.next_debit_on <= horizon,
                    Subscription.mandate_id.is_not(None),
                )
                .limit(self._batch)
            )
        ).all()

        opened = 0
        for row in rows:
            cycle = row.charges_collected + 1
            if cycle > row.term_months:
                # The term is done. Nothing renews on its own (§124).
                row.next_debit_on = None
                await db.commit()
                continue

            existing = (
                await db.scalars(
                    select(SubscriptionCharge).where(
                        SubscriptionCharge.subscription_id == row.id,
                        SubscriptionCharge.cycle_index == cycle,
                    )
                )
            ).all()
            live = [c for c in existing if c.status is not ChargeStatus.failed]
            if live:
                continue
            if len(existing) >= schedule.MAX_ATTEMPTS:
                log.error(
                    "billing: cycle %d for restaurant %s has failed %d times; "
                    "leaving it for a human",
                    cycle,
                    row.restaurant_id,
                    len(existing),
                )
                continue

            plan = BY_CODE.get(row.plan_code)
            debit_on = row.next_debit_on
            attempt = len(existing) + 1
            charge = SubscriptionCharge(
                subscription_id=row.id,
                cycle_index=cycle,
                attempt_no=attempt,
                period_start=debit_on,
                period_end=schedule.add_months(debit_on, 1),
                amount_paise=plan.monthly_paise if plan else MONTHLY_PAISE,
                txnid=schedule.txnid_for(row.id, debit_on),
                invoice_display_number=schedule.invoice_for(row.id, debit_on, attempt),
                debit_on=debit_on,
                status=ChargeStatus.scheduled,
            )
            charge.request_id = schedule.request_id_for(charge.txnid)
            db.add(charge)
            try:
                await db.commit()
            except IntegrityError:
                # ⚠️ `uq_charge_live` REFUSED IT, WHICH MEANS ANOTHER TICK GOT
                # THERE FIRST. Exactly the outcome wanted, and not an error.
                await db.rollback()
                continue
            opened += 1

        return opened

    # ------------------------------------------------------------ 3. notify

    async def _notify_due(self, db: AsyncSession) -> int:
        """`pre_debit_SI` for every scheduled cycle inside the window."""
        now = datetime.now(UTC)
        rows = (
            await db.scalars(
                select(SubscriptionCharge)
                .where(SubscriptionCharge.status == ChargeStatus.scheduled)
                .order_by(SubscriptionCharge.debit_on.asc())
                .limit(self._batch)
            )
        ).all()

        notified = 0
        for charge in rows:
            row = await db.get(Subscription, charge.subscription_id)
            if row is None or not row.mandate_id:
                continue
            instrument = (
                row.mandate_instrument.value if row.mandate_instrument else None
            )

            if not schedule.needs_predebit(instrument):
                # Net banking needs no notice; `_debit_due` takes it straight
                # from `scheduled`.
                continue

            if schedule.too_late_to_notify(charge.debit_on, now=now):
                # ⚠️ THE NOTICE CAN NO LONGER MAKE THIS DATE LEGAL, so the DATE
                # moves rather than the rule bending. A loop that was down for a
                # day arrives here, and charging on the original date would be an
                # under-notified debit the bank counts against the mandate.
                moved = schedule.earliest_debit_after(now)
                log.warning(
                    "billing: cycle %d for restaurant %s was due %s with no "
                    "notice sent; moving the debit to %s",
                    charge.cycle_index,
                    row.restaurant_id,
                    charge.debit_on,
                    moved,
                )
                charge.debit_on = moved
                await db.commit()
                continue

            if not schedule.should_notify(charge.debit_on, now=now):
                continue

            # Claim it, so a second tick cannot send a second notice.
            claimed = await db.execute(
                update(SubscriptionCharge)
                .where(
                    SubscriptionCharge.id == charge.id,
                    SubscriptionCharge.status == ChargeStatus.scheduled,
                )
                .values(status=ChargeStatus.submitted)
            )
            await db.commit()
            if claimed.rowcount == 0:
                continue

            try:
                body = await payu.pre_debit(
                    authpayuid=row.mandate_id,
                    request_id=charge.request_id
                    or schedule.request_id_for(charge.txnid),
                    debit_on=charge.debit_on,
                    amount_paise=charge.amount_paise,
                    invoice_display_number=(
                        charge.invoice_display_number
                        if instrument == "card"
                        else None
                    ),
                    mandate_seq_no=(
                        row.mandate_seq_no + 1 if instrument == "upi" else None
                    ),
                )
            except payu.PayUError as exc:
                charge.status = ChargeStatus.scheduled
                charge.last_error = str(exc)[:500]
                charge.attempts += 1
                await db.commit()
                log.warning(
                    "billing: pre-debit failed for restaurant %s: %s",
                    row.restaurant_id,
                    exc,
                )
                continue

            if str(body.get("status")) != "1":
                charge.status = ChargeStatus.scheduled
                charge.last_error = str(body.get("msg") or body)[:500]
                charge.attempts += 1
                await db.commit()
                log.warning(
                    "billing: PayU refused a pre-debit for restaurant %s: %s",
                    row.restaurant_id,
                    charge.last_error,
                )
                continue

            charge.status = ChargeStatus.notified
            charge.predebit_sent_at = datetime.now(UTC)
            charge.predebit_status = str(body.get("approvedStatus") or "sent")[:64]
            await db.commit()
            notified += 1

        return notified

    # ------------------------------------------------------------- 4. debit

    async def _debit_due(self, db: AsyncSession) -> int:
        """`si_transaction` for every notice that has aged enough."""
        now = datetime.now(UTC)
        today = now.date()
        rows = (
            await db.scalars(
                select(SubscriptionCharge)
                .where(
                    SubscriptionCharge.status.in_(
                        (ChargeStatus.notified, ChargeStatus.scheduled)
                    ),
                    SubscriptionCharge.debit_on <= today,
                )
                .order_by(SubscriptionCharge.debit_on.asc())
                .limit(self._batch)
            )
        ).all()

        debited = 0
        for charge in rows:
            row = await db.get(Subscription, charge.subscription_id)
            if row is None or not row.mandate_id:
                continue
            instrument = (
                row.mandate_instrument.value if row.mandate_instrument else None
            )

            if charge.status is ChargeStatus.scheduled:
                # Only net banking may skip the notice.
                if schedule.needs_predebit(instrument):
                    continue
            elif not schedule.may_debit(
                charge.predebit_sent_at or now, now=now
            ):
                # ⚠️ MEASURED FROM WHEN THE NOTICE WENT OUT, NOT FROM THE DATE.
                continue

            if schedule.quiet_hours_apply(instrument) and schedule.in_quiet_window(now):
                # ⚠️ DEFERRED, NEVER FAILED. NPCI asks; it does not refuse. A
                # fabricated failure here would put a `failed` row and a
                # `past_due` subscription behind a rule that refused nothing.
                log.info(
                    "billing: holding a UPI debit for restaurant %s off NPCI's "
                    "peak hours",
                    row.restaurant_id,
                )
                continue

            claimed = await db.execute(
                update(SubscriptionCharge)
                .where(
                    SubscriptionCharge.id == charge.id,
                    SubscriptionCharge.status == charge.status,
                )
                .values(status=ChargeStatus.submitted)
            )
            await db.commit()
            if claimed.rowcount == 0:
                continue

            try:
                body = await payu.si_transaction(
                    authpayuid=row.mandate_id,
                    txnid=charge.txnid,
                    amount_paise=charge.amount_paise,
                    invoice_display_number=(
                        charge.invoice_display_number
                        if instrument == "card"
                        else None
                    ),
                    mandate_seq_no=(
                        row.mandate_seq_no + 1 if instrument == "upi" else None
                    ),
                )
            except payu.PayUError as exc:
                charge.status = ChargeStatus.pending
                charge.last_error = str(exc)[:500]
                charge.attempts += 1
                await db.commit()
                # ⚠️ `pending`, NOT `failed`. We do not know whether PayU
                # received it: a timeout after the request left is exactly what
                # a successful debit we never heard about looks like. `_settle`
                # asks, rather than this guessing and possibly charging twice.
                log.warning(
                    "billing: debit for restaurant %s did not answer: %s",
                    row.restaurant_id,
                    exc,
                )
                continue

            if instrument == "upi":
                row.mandate_seq_no += 1

            await service.apply_response(
                db,
                {
                    "txnid": charge.txnid,
                    "status": str(body.get("status") or ""),
                    "mihpayid": str(body.get("payuid") or body.get("mihpayid") or ""),
                    "amount": payu.amount_field(charge.amount_paise),
                    "field9": str(body.get("field9") or ""),
                },
            )
            await db.refresh(charge)
            if charge.status is ChargeStatus.captured:
                debited += 1
                self.captured_count += 1

        return debited

    # ------------------------------------------------------------ 5. settle

    async def _settle_pending(self, db: AsyncSession) -> int:
        """Ask again about verdicts PayU had not reached.

        ⚠️ THIS IS THE LEG THAT MAKES THE WEBHOOK OPTIONAL RATHER THAN
        LOAD-BEARING. A deployment where PayU's webhook was never configured
        still collects, just later.
        """
        now = datetime.now(UTC)
        rows = (
            await db.scalars(
                select(SubscriptionCharge)
                .where(
                    SubscriptionCharge.status.in_(
                        (ChargeStatus.pending, ChargeStatus.submitted)
                    )
                )
                .order_by(SubscriptionCharge.updated_at.asc())
                .limit(self._batch)
            )
        ).all()

        settled = 0
        for charge in rows:
            row = await db.get(Subscription, charge.subscription_id)
            if row is None:
                continue
            instrument = (
                row.mandate_instrument.value if row.mandate_instrument else None
            )
            # ⚠️ `as_utc` FOR THE SAME REASON `may_debit` USES IT — these
            # columns come back naive under SQLite and aware under asyncpg.
            stamped = as_utc(charge.updated_at) or as_utc(charge.created_at)
            waited = now - stamped if stamped else schedule.settle_after(instrument)
            if waited < schedule.settle_after(instrument):
                continue

            try:
                body = await payu.verify_payment(charge.txnid)
            except payu.PayUError as exc:
                charge.attempts += 1
                charge.last_error = str(exc)[:500]
                await db.commit()
                continue

            found = payu.read_transaction(body, charge.txnid)
            if found is None:
                # ⚠️ PayU HAS NO RECORD, SO THE DEBIT NEVER LANDED. Safe to
                # fail and retry as a new attempt — the only case in which
                # "PayU does not know about it" is reliable evidence.
                if charge.attempts >= schedule.MAX_ATTEMPTS:
                    charge.status = ChargeStatus.failed
                    charge.last_error = "PayU has no record of this transaction"
                else:
                    charge.status = ChargeStatus.scheduled
                charge.attempts += 1
                await db.commit()
                continue

            await service.apply_response(db, {**found, "txnid": charge.txnid})
            settled += 1

        return settled
