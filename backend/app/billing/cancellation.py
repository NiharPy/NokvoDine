"""Leaving: an owner ends their plan, and 30 days later the data goes.

README §182. Four things happen, in this order, and the gaps between them are
the whole design:

    press       balance for the rest of the term is quoted and PAID
                `cancel_requested_at` / `cancel_effective_on` are stamped
                the mandate is cancelled at Cashfree
                ⚠️ `status` IS NOT TOUCHED — see below
    term end    `status = cancelled`, `ended_at` stamped, kitchen shut,
                WhatsApp released
    +30 days    the restaurant is purged
    any time    Reactivate, until the purge runs

⚠️ **`status` DOES NOT MOVE WHEN THE BUTTON IS PRESSED, AND THAT IS NOT
TIDINESS.** `Subscription.has_priority` requires `status is active`, so flipping
to `cancelled` at press time would strip discovery priority from a restaurant
that has paid for this term and is still being served under it. They bought the
term; they keep every part of it. The decision lives in `cancel_requested_at`
until the term actually ends, which is also what makes Reactivate a matter of
clearing two columns rather than reconstructing a state.

⚠️ **THE PURGE CLOCK STARTS AT `ended_at`, NOT AT THE PRESS.** Terms §12.3
grants the 30-day export window from termination, and §12.2 keeps the term
running. A 6-month plan cancelled in month one is served for five more months
and purged a month after that. Anybody reading "deleted 30 days after
cancellation" as "30 days after the button" will size this wrong.

⚠️ **AND THIS MODULE CLOSES A KITCHEN, WHICH `app/billing/golive.py` FORBIDS
IN CAPITALS.** That module says `open_if_ready` writes `accepts_orders = True`
and "NOTHING IN `app/billing/` EVER WRITES IT FALSE… A future reader who adds a
'shut them off when past_due' branch here would be reversing a decision this
module exists to protect." `app/billing/trial.py` is the one existing exception
and states the test an exception has to pass:

    §71.6   a restaurant that HAS paid, whose gateway had a bad afternoon
    trial   a restaurant that has never paid, at the end of a window it was
            told the length of before it started
    here    a restaurant that ASKED TO LEAVE, at the end of a term it chose,
            paid for in full, and was served for every day of

This is further from §71.6 than the trial is. A failed charge is an accident
and the diners notice first; this is the owner's own decision, taken in their
own console, with the date shown to them before they confirmed it. If it is
ever widened to fire on anything the owner did not press — `past_due`, a
gateway verdict, a support ticket — it becomes exactly the branch §71.6 forbids.

⚠️ **THE PURGE IS OFF UNTIL SOMEBODY SWITCHES IT ON.**
`settings.cancellation_purge_enabled` defaults False — it is the only
unattended hard delete in the system, and the term-end half must be watched
behaving on a real restaurant before anything is destroyed on a timer. Shutting
a kitchen is reversible; this is not.
"""

from __future__ import annotations

import asyncio
import logging
import secrets
from datetime import UTC, date, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.billing import cashfree
from app.core.config import settings
from app.core.db import as_utc
from app.core.observability import beat, capture_loop_error, register_loop
from app.models.restaurant import Restaurant
from app.models.subscription import Subscription, SubscriptionStatus

log = logging.getLogger("nokvo.billing.cancellation")


#: How long a departed restaurant's data is kept before it is destroyed.
#:
#: ⚠️ **MEASURED FROM `ended_at`, THE DAY THE TERM ENDED** — not from the day
#: the owner pressed the button. `app/legal/terms/v4.md` §12.3 gives them 30
#: days from termination to ask for an export, and a window that expired before
#: the service did would be a promise broken by arithmetic.
PURGE_AFTER = timedelta(days=30)

#: How long after `cancel_effective_on` the sweeper will still shut a kitchen.
#:
#: ⚠️ THERE IS NO UPPER BOUND ON PURPOSE. A deployment that was down for a week
#: must still shut the kitchens whose terms ended while it was, and a cutoff
#: here would silently leave a cancelled restaurant trading forever. The pass
#: is idempotent — `ended_at` is what makes it a no-op the second time.


def txnid_for(subscription_id: int, on: date | None = None) -> str:
    """Our id for the balance payment. `xk<id>-<yymm>-<8 hex>`.

    ⚠️ **THE `xk` PREFIX IS LOAD-BEARING**, exactly as `nk`, `mk` and `dk` are.
    `app/billing/service.py:apply_response` routes an incoming Cashfree webhook
    by prefix, and this is the FOURTH product sharing that one endpoint. The
    direction that matters is this one being mistaken for `nk…`: that path is
    `_apply_consent`, which registers a standing instruction.

    ⚠️ AND THE RANDOM SUFFIX IS NOT DECORATION, for the reason all three
    siblings give: the id must be unique at the merchant forever, including
    across a dropped development database, and a gateway's refusal for a
    duplicate does not say that is what happened.
    """
    when = on or datetime.now(UTC).date()
    return f"xk{subscription_id}-{when:%y%m}-{secrets.token_hex(4)}"


def is_cancellation_txnid(txnid: str | None) -> bool:
    return bool(txnid) and txnid.startswith("xk")


class CancellationError(Exception):
    """A cancellation that must not proceed, with a sentence for the owner."""


def months_remaining(row: Subscription, *, now: datetime | None = None) -> int:
    """Whole months still to run, counting the one in progress as gone.

    ⚠️ **ROUNDS DOWN, AND THAT IS THE DIRECTION IT MUST ROUND.** A part-month
    already being served has already been charged — `next_debit_on` moved at
    the start of it — so counting it again would bill twice for one month. When
    in doubt this function undercharges, because the alternative is taking
    money the contract does not entitle us to at the exact moment somebody is
    already unhappy enough to leave.
    """
    ends = as_utc(row.term_ends_at)
    if ends is None:
        return 0
    moment = now or datetime.now(UTC)
    if ends <= moment:
        return 0
    return max(0, (ends - moment).days // 30)


def balance_paise(row: Subscription, *, now: datetime | None = None) -> int:
    """What settling the rest of the term costs, in paise.

    ⚠️ **`row.monthly_paise`, NEVER `plan.monthly_paise`.** The catalogue figure
    is a ₹7,500 CEILING; the row carries the price a rep actually agreed, which
    is what the mandate registered and what the bank has been debiting. Reading
    the plan here would overcharge every restaurant that negotiated — and
    `app/api/billing.py` did exactly that until README §182, so this is a
    mistake with a track record rather than a hypothetical one.
    """
    return months_remaining(row, now=now) * row.monthly_paise


def pending(row: Subscription) -> bool:
    """Whether this restaurant is on its way out."""
    return row.cancel_requested_at is not None


async def start(db: AsyncSession, row: Subscription) -> tuple[str, int]:
    """Mint the balance payment for a cancellation the owner has asked for.

    Returns `(txnid, balance_paise)`. Writes NOTHING that ends anything — the
    cancellation is recorded by `apply_payment` once the money lands, or by
    `complete` directly when there is nothing to pay.

    ⚠️ **A FRESH TXNID EVERY TIME, AND THE OLD ONE IS ABANDONED.** An owner who
    opens the dialog, wanders off and comes back an hour later must get a
    current quote: the balance shrinks as the term runs down, and a stale
    session would charge them for a month they have since been served. The
    unique constraint is on the column, so only the last one can ever be paid.
    """
    if row.status in (SubscriptionStatus.cancelled, SubscriptionStatus.halted):
        raise CancellationError("This plan has already ended.")
    if pending(row):
        raise CancellationError("This plan is already set to end.")

    row.cancel_txnid = txnid_for(row.id)
    return row.cancel_txnid, balance_paise(row)


async def complete(
    db: AsyncSession, row: Subscription, *, reason: str | None = None
) -> Subscription:
    """Record the cancellation and stop the mandate. The money is settled.

    ⚠️ **THE GATEWAY CALL COMES FIRST AND IS NOT BEST-EFFORT.** If Cashfree
    refuses, this raises and nothing is written: a row marked cancelled beside
    a mandate still collecting is the one failure here that nobody would
    notice, because every screen on our side would look correct while the
    restaurant's bank statement did not.

    ⚠️ **`status` IS UNTOUCHED.** See the module docstring. The kitchen keeps
    trading, keeps its discovery priority, and keeps every feature of the plan
    until `cancel_effective_on`, because all of that is what the term bought.
    """
    if row.mandate_id:
        await cashfree.cancel_subscription(row.mandate_id)
        log.info(
            "cancellation: mandate %s cancelled for subscription %s",
            row.mandate_id, row.id,
        )

    now = datetime.now(UTC)
    row.cancel_requested_at = now
    # ⚠️ THE TERM'S OWN END, COPIED. Terms §12.1 wants 30 days' notice or the
    # term renews; README §182 waives that for a self-serve press, because a
    # button that quietly commits somebody to another six months for pressing
    # it 29 days early is a dark pattern rather than a notice period. Whenever
    # it is pressed, service ends when the term they paid for ends.
    row.cancel_effective_on = as_utc(row.term_ends_at) or now
    if reason:
        row.cancellation_reason = reason[:200]
    return row


async def reactivate(db: AsyncSession, row: Subscription) -> Subscription:
    """Undo a cancellation that has not been purged yet.

    ⚠️ **THIS DOES NOT BRING THE MANDATE BACK, AND MUST NOT PRETEND TO.**
    Cashfree has no un-cancel; the standing instruction is gone. What this
    restores is the data and, if the term is still running, the service they
    already paid for. Collecting again needs a new mandate through the ordinary
    checkout — which is why `status` is returned to `pending_mandate` once the
    term has ended, the one state `service.consent_form` will register from.

    ⚠️ **`trial_started_at` IS NOT CLEARED**, here or anywhere. It is the
    once-ever marker; resetting it on the way back in would hand out a second
    free trial to anybody willing to leave and return.
    """
    if row.ended_at is not None:
        # The term ran out while they were away: the kitchen is shut and the
        # WhatsApp number was released. They are re-subscribing, not resuming.
        row.status = SubscriptionStatus.pending_mandate
    row.cancel_requested_at = None
    row.cancel_effective_on = None
    row.ended_at = None
    row.cancel_txnid = None
    row.cancellation_reason = None
    log.info("cancellation: subscription %s reactivated", row.id)
    return row


async def apply_payment(db: AsyncSession, txnid: str, fields: dict) -> None:
    """A verified Cashfree verdict on a balance payment.

    ⚠️ THE CALLER HAS VERIFIED THE SIGNATURE. Reached only from
    `app/billing/service.py:apply_response`, which runs `verify_webhook` first.
    """
    from app.billing.service import _SUCCESS

    row = await db.scalar(
        select(Subscription).where(Subscription.cancel_txnid == txnid)
    )
    if row is None:
        # Not an error: Cashfree retries anything it is told failed, and a test
        # key pointed at a live endpoint produces ids we have never seen.
        log.info("cancellation: ignoring a verdict for unknown txnid %s", txnid)
        return

    status_word = (fields.get("status") or "").strip().lower()
    if status_word not in _SUCCESS:
        log.info(
            "cancellation: balance payment %s came back %r — nothing ends",
            txnid, status_word,
        )
        return

    if pending(row):
        # A redelivery. Cashfree retries, and ending an already-ended plan a
        # second time would call the gateway again for a mandate that is gone.
        log.info("cancellation: %s is already recorded", txnid)
        return

    await complete(db, row)
    await db.commit()
    log.info("cancellation: subscription %s settled and ending", row.id)


# ---------------------------------------------------------------- the sweeper

#: The eleventh advisory-lock namespace. `0x4E4B5307` is the billing
#: reconciler's; `0x4E4B5305` is double-booked by the catalog syncer and the
#: Pidge wallet monitor, which is a pre-existing collision and not one to copy.
LOCK_NAMESPACE = 0x4E4B5308

#: Slow on purpose, and for `BillingReconciler`'s reason: everything this loop
#: looks for is a DATE, days in the making. A term that ended at midnight does
#: not need the kitchen shut in the same second, and a purge waiting 30 days
#: does not care about 15 minutes. A loop that wakes often to find nothing is
#: pure cost.
IDLE_SECONDS = 900.0

#: How many restaurants one tick will end or purge. Small, because each one is
#: a Graph call or a sixteen-table cascade, and a tick that tried to do fifty
#: would hold a transaction open long enough to matter.
BATCH = 10


class CancellationSweeper:
    """Ends terms that have run out, and purges what has sat 30 days.

    Two passes on one loop because they are two points on one timeline, and
    splitting them across two loops would mean two heartbeats, two locks and
    two places to look when a restaurant is stuck between them.
    """

    def __init__(self, session_factory, *, idle_seconds: float = IDLE_SECONDS):
        self._sessions = session_factory
        self._idle = idle_seconds
        self._stopping = asyncio.Event()
        self._task: asyncio.Task | None = None
        self._ended = 0
        self._purged = 0

    async def start(self) -> None:
        self._stopping.clear()
        # Declared BEFORE the task exists, so a loop that dies on its first
        # tick is a STALE heartbeat rather than an absent metric — an alert
        # cannot fire on a series that was never created.
        register_loop("cancellation_sweeper", self._idle)
        self._task = asyncio.create_task(self._run(), name="cancellation-sweeper")
        log.info("cancellation sweeper started (every %.0fs)", self._idle)

    async def stop(self) -> None:
        self._stopping.set()
        if self._task is not None:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
            self._task = None
        log.info(
            "cancellation sweeper stopped (%d ended, %d purged)",
            self._ended, self._purged,
        )

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.drain_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — outlive any error
                log.exception("cancellation sweeper tick failed")
                capture_loop_error("cancellation_sweeper", exc)
            finally:
                # ⚠️ `finally`, SO A TICK THAT RAISED STILL COUNTS AS ALIVE.
                beat("cancellation_sweeper")
            await asyncio.sleep(self._idle)

    async def _owns(self, db) -> bool:
        """Claim this tick for the current transaction, across replicas.

        ⚠️ `pg_try_advisory_xact_lock`, NOT the blocking form. A second worker
        that could not get the lock must move on and try again next tick.

        Non-Postgres returns True: the offline suite runs on SQLite, which has
        no advisory locks and also no second worker.
        """
        from sqlalchemy import text

        if db.bind is None or db.bind.dialect.name != "postgresql":
            return True
        got = await db.execute(
            text("SELECT pg_try_advisory_xact_lock(:ns, 0)"),
            {"ns": LOCK_NAMESPACE},
        )
        return bool(got.scalar())

    async def drain_once(self) -> dict[str, int]:
        async with self._sessions() as db:
            # ⚠️ FIRST, BEFORE ANY WORK. One worker per tick across the whole
            # deployment; the loser returns and tries again next interval.
            if not await self._owns(db):
                return {"ended": 0, "purged": 0}
            ended = await self._end_due(db)
            purged = await self._purge_due(db)
        self._ended += ended
        self._purged += purged
        return {"ended": ended, "purged": purged}

    async def _end_due(self, db) -> int:
        """The term ran out. Shut the kitchen and hand the number back.

        ⚠️ **THIS IS THE ONE PLACE IN `app/billing/` OTHER THAN `trial.py` THAT
        WRITES `accepts_orders = False`**, and the module docstring carries the
        argument for why that is allowed here. Read it before widening this
        query by so much as one column: the condition is a date the OWNER set
        by pressing a button, and it must never become a date anything else
        set.

        ⚠️ IT TOUCHES NOTHING IN FLIGHT, exactly as `trial.expire_due` does not.
        Orders already cooking or out for delivery are left alone; shutting the
        kitchen stops NEW ones.
        """
        now = datetime.now(UTC)
        rows = (
            (
                await db.execute(
                    select(Subscription)
                    .where(
                        Subscription.cancel_effective_on.is_not(None),
                        Subscription.cancel_effective_on <= now,
                        Subscription.ended_at.is_(None),
                    )
                    .limit(BATCH)
                )
            )
            .scalars()
            .all()
        )

        ended = 0
        for row in rows:
            restaurant = await db.get(Restaurant, row.restaurant_id)
            if restaurant is None:
                # Already gone by another route. Stamp it so this row stops
                # being selected forever.
                row.ended_at = now
                row.status = SubscriptionStatus.cancelled
                ended += 1
                continue

            log.warning(
                "restaurant %s (%r) term ended — shutting the kitchen",
                restaurant.id, restaurant.name,
            )
            restaurant.accepts_orders = False
            row.status = SubscriptionStatus.cancelled
            row.ended_at = now
            await self._release_whatsapp(db, restaurant.id)
            ended += 1

        if ended:
            await db.commit()
        return ended

    async def _release_whatsapp(self, db, restaurant_id: int) -> None:
        """Retire our record and hand the number back to its owner.

        ⚠️ **TWO ACTS, AND ONLY ONE OF THEM IS OURS TO KEEP.** The connection
        row is retired rather than deleted because it is the audit trail of a
        connection that existed; the NUMBER is deregistered at Meta because it
        belongs to the restaurant and Terms §12.3 promises the integration is
        disconnected when they leave.

        ⚠️ **BEST-EFFORT, AND DELIBERATELY SO.** A Graph failure here must not
        keep a cancelled restaurant trading — the kitchen is already shut by
        the caller, and a number still registered is a support conversation
        rather than an outage. It is logged at WARNING so it is one somebody
        can have.
        """
        from app.models.whatsapp import WhatsAppAccount
        from app.onboarding.service import OnboardingService

        account = await db.scalar(
            select(WhatsAppAccount).where(
                WhatsAppAccount.restaurant_id == restaurant_id
            )
        )
        if account is None:
            return

        try:
            service = OnboardingService(db)
            if account.phone_number_id:
                await service.deregister(account)
            await service.disconnect(account, actor="cancellation-sweeper")
        except Exception:  # noqa: BLE001 — never block a cancellation
            log.exception(
                "could not release WhatsApp for restaurant %s; the kitchen is "
                "shut regardless", restaurant_id,
            )

    async def _purge_due(self, db) -> int:
        """30 days after the term ended, the restaurant is destroyed.

        ⚠️ **GATED ON `settings.cancellation_purge_enabled`, WHICH DEFAULTS
        FALSE.** This is the only unattended hard delete in the system. Every
        other loop sends a message or moves a status; this one runs the
        sixteen-table cascade with nobody watching and no undo.

        ⚠️ **AN AUDIT ROW IS WRITTEN FIRST, IN THE SAME TRANSACTION**, for
        `delete_restaurant`'s reason: `admin_audit_log` carries no foreign key
        to `restaurants`, so it survives the cascade and becomes the only
        remaining evidence that this tenant existed. Recording it afterwards
        would let the delete commit and the record fail.

        ⚠️ **TAX INVOICES AND PAYOUTS SURVIVE THIS.** Both moved to `SET NULL`
        in README §182 precisely because this pass exists — GST requires the
        invoices for 8 years and the policy promises exactly that. A purge that
        destroyed them would be this system breaking its own published
        undertaking on a timer.
        """
        if not settings.cancellation_purge_enabled:
            return 0

        from app.models.audit import AdminAuditEvent
        from app.models.document import RestaurantDocument

        cutoff = datetime.now(UTC) - PURGE_AFTER
        rows = (
            (
                await db.execute(
                    select(Subscription)
                    .where(
                        Subscription.ended_at.is_not(None),
                        Subscription.ended_at < cutoff,
                    )
                    .limit(BATCH)
                )
            )
            .scalars()
            .all()
        )

        purged = 0
        for row in rows:
            restaurant = await db.get(Restaurant, row.restaurant_id)
            if restaurant is None:
                continue

            # Read BEFORE the cascade — afterwards there is nothing naming
            # these files, and an orphaned business PAN is somebody's identity
            # document that nobody can find to delete.
            blobs = (
                (
                    await db.execute(
                        select(RestaurantDocument.blob_name).where(
                            RestaurantDocument.restaurant_id == restaurant.id
                        )
                    )
                )
                .scalars()
                .all()
            )

            # ⚠️ NOT `app/core/audit.py:record`, WHICH REQUIRES A `User`. There
            # is no actor here — that is the point of the feature — and
            # inventing one would put a person's name on a delete nobody
            # performed. `actor_user_id` is nullable for exactly this.
            db.add(
                AdminAuditEvent(
                    actor_user_id=None,
                    actor_name="cancellation-sweeper",
                    action="restaurant.purged",
                    target_type="restaurant",
                    target_id=restaurant.id,
                    detail={
                        "slug": restaurant.slug,
                        "name": restaurant.name,
                        "ended_at": row.ended_at.isoformat() if row.ended_at else None,
                        "purge_after_days": PURGE_AFTER.days,
                        "kyc_blobs": list(blobs),
                    },
                )
            )
            log.warning(
                "purging restaurant %s (%r, slug %r): term ended %s, %d days ago",
                restaurant.id, restaurant.name, restaurant.slug,
                row.ended_at, PURGE_AFTER.days,
            )
            await db.delete(restaurant)
            purged += 1

        if purged:
            await db.commit()
        return purged
