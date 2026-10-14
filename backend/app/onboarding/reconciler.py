"""Polling onboarding to completion.

THE REASON THIS EXISTS: Gupshup documents no webhook that fires when embedded
signup finishes. Their own support notes say so explicitly for the OBO-to-
Embedded conversion, and nothing in the partner docs contradicts it for the
main flow. So there is no event to react to — an account reaches `live` because
something asked, or it never reaches it at all.

Same shape as `OutboxRelay`, `Notifier` and `PreferenceProjector`, and started
beside them: a factory rather than a session (each tick owns its transaction),
a bounded batch, backoff when idle, `drain_once()` public so tests drive it
deterministically, and a loop that outlives any error. The fourth loop of this
kind in the codebase — at this point the pattern is the house style, and
deviating from it would be the surprising choice.

ONE DIFFERENCE FROM THE OTHER THREE, and it is deliberate. Those drain a queue
and stop when it is empty; this one polls an external system on a fixed
interval, so a "successful" tick that changed nothing is the normal case rather
than a signal to speed up. It backs off on emptiness, not on failure.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.config import settings
from app.core.observability import (
    FLOWS_MISSING,
    beat,
    capture_loop_error,
    register_loop,
)
from app.models.restaurant import Restaurant
from app.models.whatsapp import ACTIVE, POLLED, WhatsAppAccount
from app.onboarding.provider import OnboardingProvider
from app.onboarding.service import OnboardingService

log = logging.getLogger("nokvo.onboarding.reconciler")

#: Advisory-lock namespace for the onboarding reconciler's tick.
#:
#: ⚠️ ADDED WHEN THE DEPLOYMENT GAINED A SECOND WORKER. Every other
#: background loop already guarded itself — the relay, the SLA sweeper,
#: the delivery dispatcher and the wallet warner with
#: `pg_try_advisory_xact_lock`, the notifier and rider notifier with
#: `SKIP LOCKED`. These two did not, which was harmless while exactly
#: one process existed and becomes polling Gupshup twice for every signup
#: the moment a second one does.
LOCK_NAMESPACE = 0x4e4b5306

ACTOR = "reconciler"

# Bounded so one tick cannot spend minutes inside the provider API while a
# console request waits on the same partner token.
BATCH = 20

# A restaurant can sit in `awaiting_meta` for days — business verification is
# not fast. Polling every account every tick would be pointless load on the
# partner API, so each account is revisited on its own interval.
MIN_INTERVAL = timedelta(seconds=20)

# ⚠️ THE REPAIR PASS GETS ITS OWN, MUCH LONGER INTERVAL, AND THE DIFFERENCE IS
# THE POINT. `MIN_INTERVAL` is 20 seconds because a restaurant is sitting there
# watching an onboarding finish. A flow repair has nobody waiting: the tenant is
# already live and already taking orders through the button cart. Reusing 20
# seconds meant a WABA that genuinely cannot hold flows was retried against Meta
# roughly 4,300 times a day, forever — a repair that becomes a rate-limit, which
# would eventually cost the tenants who CAN be repaired.
#
# An hour still fixes a transient failure well within the day it happened, and
# `nokvo_flows_missing` is what surfaces one that is not transient.
REPAIR_INTERVAL = timedelta(hours=1)

#: How often a flow we hold an id for but have not got PUBLISHED is retried.
#:
#: ⚠️ **FIVE MINUTES, AND IT IS A DIFFERENT QUESTION FROM `REPAIR_INTERVAL`
#: (§236).** That hour exists for a reason the code states: "a WABA that
#: genuinely cannot hold flows would otherwise be retried against Meta on every
#: tick, forever — turning a repair into a rate-limit." That argument is about
#: PROVISIONING against a broken WABA, where failure is the steady state.
#:
#: Publishing a draft we already hold an id for is the opposite case: §234
#: measured that Meta refuses it only because it has not yet health-checked the
#: endpoint, and that the same publish succeeds minutes later with no change. So
#: the failure is expected, short-lived, and known to clear — which is exactly
#: when a short retry is right and an hour is not. A restaurant onboarded at
#: 10:00 had no forms until 11:00; it has them by 10:05.
#:
#: ⚠️ **AND IT IS BOUNDED BY HOW LITTLE THERE IS TO DO.** The pass only looks at
#: accounts whose `flow_status` records a flow as not PUBLISHED, which is a set
#: that empties itself: every success removes a row from it. A tenant whose
#: flows are all published costs one indexed query and no Graph call at all.
PUBLISH_RETRY_INTERVAL = timedelta(minutes=5)


#: How long an unpaid, unconnected restaurant is left alone before it is
#: deleted. ⚠️ LONG ENOUGH TO SURVIVE A LUNCH BREAK AND A FAILED CARD. A rep
#: whose owner has to fetch a different card, or who comes back after a service
#: call, must not find the restaurant gone and the slug still taken — which is
#: the one outcome worse than the litter this exists to clear.
ABANDONED_AFTER = timedelta(hours=24)


class OnboardingReconciler:
    def __init__(
        self,
        session_factory: async_sessionmaker,
        provider: OnboardingProvider | None = None,
        *,
        batch_size: int = BATCH,
        idle_seconds: float | None = None,
    ) -> None:
        self._sessions = session_factory
        self._provider = provider
        self._batch = batch_size
        self._idle = (
            idle_seconds
            if idle_seconds is not None
            else settings.onboarding_poll_seconds
        )
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self.polled_count = 0
        self.promoted_count = 0
        #: When the publish-retry pass last ran. See `PUBLISH_RETRY_INTERVAL`.
        self._published_at: datetime | None = None

    # ------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        self._stopping.clear()
        # Declared BEFORE the task exists, so a loop that dies on its
        # first tick is a STALE heartbeat rather than an absent metric —
        # an alert cannot fire on a series that was never created.
        register_loop("onboarding_reconciler", self._idle)
        self._task = asyncio.create_task(self._run(), name="onboarding-reconciler")
        log.info("onboarding reconciler started (every %.0fs)", self._idle)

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
            "onboarding reconciler stopped (polled=%d promoted=%d)",
            self.polled_count, self.promoted_count,
        )

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                await self.drain_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — outlive any error
                log.exception("onboarding reconciler tick failed")
                # Counted, and reported to Sentry at most once an hour for this
                # loop. See `capture_loop_error` on why the rate limit matters.
                capture_loop_error("onboarding_reconciler", exc)
            finally:
                # ⚠️ `finally`, SO A TICK THAT RAISED STILL COUNTS AS ALIVE.
                # The heartbeat answers "is this loop running", not "is it
                # succeeding" — a loop catching an error every tick is very
                # much still running, and `nokvo_loop_errors_total` is what
                # says it is unhappy. Conflating the two would hide a dead
                # loop behind a healthy-looking error rate, or the reverse.
                beat("onboarding_reconciler")

            await asyncio.sleep(self._idle)

    # ------------------------------------------------------------------ work
    async def _owns(self, db) -> bool:
        """Claim this tick for the current transaction, across replicas.

        ⚠️ `pg_try_advisory_xact_lock`, NOT the blocking form. A second worker
        that could not get the lock must move on and try again next tick — a
        loop that queued behind its twin would drift a whole interval every
        time and eventually run them back to back.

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

    async def _repair_flows(self, db, service, cutoff) -> int:
        """Give LIVE accounts the flows their onboarding failed to provision.

        ⚠️ THE SECOND HALF OF A TRADE THAT ONLY HAD ITS FIRST HALF.
        `activate()` provisions the three flows best-effort so that a flow which
        will not build cannot stop a restaurant going live — right. But `POLLED`
        is `(link_sent, awaiting_meta)`, so a live account is never revisited,
        and an id that came back null stayed null **forever**. The symptom was
        "the bot stopped using flows", weeks after the Meta call that failed.

        ⚠️ BACKED OFF BY `polled_at`, THE SAME FIELD AND CUTOFF THE POLL ABOVE
        USES. A WABA that genuinely cannot hold flows would otherwise be retried
        against Meta on every tick, forever — turning a repair into a
        rate-limit. Reusing the field means no migration and one backoff to
        reason about.

        The gauge is set even when it is zero, so "no tenant is missing a flow"
        is a value on a dashboard rather than an absent series.
        """
        rows = (
            (
                await db.execute(
                    select(WhatsAppAccount)
                    .where(
                        WhatsAppAccount.status.in_(ACTIVE),
                        # ⚠️ EVERY LIVE ACCOUNT, NOT ONLY THE ONES MISSING
                        # SOMETHING — AND THIS IS THE THIRD TIME THIS CODEBASE
                        # HAS HAD TO LEARN IT.
                        #
                        # §68's repair sat behind "nothing is mid-onboarding".
                        # The Flow-key repair sat behind "no flow id is null".
                        # This one sat behind "some column is null" — and the
                        # moment a tenant was fully populated it was never
                        # selected again, so `_repair_tracking_endpoint` never
                        # ran for the only account in production. Found by
                        # checking Meta rather than by reading the code.
                        #
                        # The distinction that matters: a null column is state
                        # WE own, and can be repaired once. A registered
                        # `endpoint_uri` is state META owns — it drifts when
                        # `PUBLIC_BASE_URL` changes, when somebody edits the
                        # dashboard, or when a flow is re-provisioned. External
                        # state cannot be reconciled by a one-shot check; it has
                        # to be re-read.
                        #
                        # The cost is one Graph GET per live tenant per
                        # REPAIR_INTERVAL, which is an hour. `repair_flows`
                        # returns early from everything else when nothing is
                        # missing.
                        # ⚠️ THE BACKOFF IS IN SQL, NOT PYTHON, matching the
                        # poll above. SQLite hands back naive datetimes and
                        # `cutoff` is aware, so comparing in Python raises
                        # `can't compare offset-naive and offset-aware` — on the
                        # offline suite only, which is the worst place for a
                        # difference between test and production to live.
                        or_(
                            WhatsAppAccount.polled_at.is_(None),
                            WhatsAppAccount.polled_at < cutoff,
                        ),
                    )
                    .order_by(WhatsAppAccount.polled_at.asc().nullsfirst())
                    .limit(self._batch)
                )
            )
            .scalars()
            .all()
        )

        for flow, column in (
            ("cart", WhatsAppAccount.cart_flow_id),
            ("customize", WhatsAppAccount.customize_flow_id),
            ("tracking", WhatsAppAccount.tracking_flow_id),
            # Counted as a flow because it fails like one: no key, no tracker.
            ("key", WhatsAppAccount.flow_key_uploaded_at),
        ):
            outstanding = await db.scalar(
                select(func.count())
                .select_from(WhatsAppAccount)
                .where(
                    WhatsAppAccount.status.in_(ACTIVE), column.is_(None)
                )
            )
            FLOWS_MISSING.labels(flow=flow).set(int(outstanding or 0))

        repaired = 0
        attempted = 0
        for account in rows:
            # ⚠️ STAMPED BEFORE THE ATTEMPT AND COMMITTED WHETHER OR NOT IT
            # WORKED. Committing only on success is what turns a repair into a
            # rate-limit: a WABA that genuinely cannot hold flows fails, leaves
            # `polled_at` unwritten, and is retried on the very next tick —
            # three Meta calls every thirty seconds, forever. The backoff has to
            # cost the same whether the attempt succeeded or not.
            account.polled_at = datetime.now(UTC)
            attempted += 1
            try:
                if await service.repair_flows(account):
                    repaired += 1
            except Exception:  # noqa: BLE001 — one tenant must not stop the rest
                log.exception(
                    "flow repair failed for restaurant %s", account.restaurant_id
                )
        if attempted:
            await db.commit()
        return repaired

    async def drain_once(self) -> int:
        """Poll one batch of mid-onboarding accounts. Returns how many were polled."""
        cutoff = datetime.now(UTC) - MIN_INTERVAL

        async with self._sessions() as db:
            # ⚠️ FIRST, BEFORE ANY WORK. One worker per tick across the whole
            # deployment; the loser returns 0 and tries again next interval.
            if not await self._owns(db):
                return 0

            rows = (
                (
                    await db.execute(
                        select(WhatsAppAccount)
                        .where(
                            WhatsAppAccount.status.in_(POLLED),
                            or_(
                                WhatsAppAccount.polled_at.is_(None),
                                WhatsAppAccount.polled_at < cutoff,
                            ),
                        )
                        .order_by(WhatsAppAccount.polled_at.asc().nullsfirst())
                        .limit(self._batch)
                    )
                )
                .scalars()
                .all()
            )
            service = OnboardingService(db, self._provider)
            polled = 0

            # ⚠️ NO EARLY RETURN WHEN THERE IS NOTHING TO POLL. The repair pass
            # below runs on LIVE accounts, and a deployment in steady state has
            # none mid-onboarding — which is precisely when a flow that failed
            # to provision months ago needs fixing. Returning here made the
            # repair unreachable in the only situation it exists for.
            for account in rows:
                was_live = account.went_live_at is not None
                try:
                    await service.poll(account, actor=ACTOR)
                except Exception:  # noqa: BLE001
                    # One tenant's provider error must not stop the others in
                    # this batch from being polled.
                    log.exception(
                        "polling restaurant %s failed", account.restaurant_id
                    )
                    continue
                polled += 1
                self.polled_count += 1
                if not was_live and account.went_live_at is not None:
                    self.promoted_count += 1

            # Its own cutoff — see `REPAIR_INTERVAL`. Nobody is waiting on a
            # repair, and Meta's API is not free.
            polled += await self._repair_flows(
                db, service, datetime.now(UTC) - REPAIR_INTERVAL
            )

            # ⚠️ **ITS OWN CLOCK, NOT `polled_at` (§236).** The backoff that
            # gates the repair above is written on the account, and a freshly
            # promoted one has it stamped seconds ago — so reusing it would skip
            # exactly the tenant whose drafts are waiting. Held in memory
            # because it paces a PASS rather than an account: a restart costs
            # one early retry, which is the harmless direction.
            now = datetime.now(UTC)
            if (
                self._published_at is None
                or now - self._published_at >= PUBLISH_RETRY_INTERVAL
            ):
                self._published_at = now
                polled += await self._publish_drafts(db, service)

            polled += await self._reap_abandoned(db)

            return polled

    async def _publish_drafts(self, db, service) -> int:
        """Publish any flow we hold an id for and have not got PUBLISHED yet.

        ⚠️ **THIS EXISTS BECAUSE THE HOURLY BACKOFF WAS ANSWERING THE WRONG
        QUESTION (§236).** `_repair_flows` is gated on `polled_at` a whole hour
        back, and a freshly onboarded account has `polled_at` stamped seconds
        ago by its own promotion — so the account that most needs its flows
        published is the one the sweep is guaranteed to skip. Restaurant 17 went
        live with three drafts and stayed that way until somebody ran the repair
        by hand.

        ⚠️ **IT RETRIES ALL THREE TOGETHER RATHER THAN STAGGERING THEM**, because
        they share ONE endpoint — `/api/webhooks/flows/<flow_endpoint_token>`,
        one token per account — so a single health check unblocks every
        data-exchange flow on that tenant. Restaurant 17's three published in
        the same run, seconds apart. Spacing them out would make the last wait
        for nothing.

        Returns how many accounts it looked at, for the tick's own count.
        """
        accounts = (
            (
                await db.execute(
                    select(WhatsAppAccount)
                    .where(
                        # ⚠️ `ACTIVE`, THE SAME SET THE OTHER PASSES USE — live
                        # AND migrating. A tenant mid-migration still has
                        # diners, so its drafts matter just as much.
                        WhatsAppAccount.status.in_(ACTIVE),
                        WhatsAppAccount.flow_status.isnot(None),
                    )
                    .limit(self._batch)
                )
            )
            .scalars()
            .all()
        )
        # ⚠️ FILTERED IN PYTHON, NOT SQL. `flow_status` is a JSON map keyed by
        # column name and the predicate is "any value is not PUBLISHED" — which
        # Postgres can express and SQLite cannot, and this loop runs against
        # both. The row count is one per tenant, so the cost is the query, not
        # the scan.
        waiting = [
            a for a in accounts
            if any(
                str(v).upper() != "PUBLISHED"
                for v in (a.flow_status or {}).values()
            )
        ]
        if not waiting:
            return 0

        for account in waiting:
            try:
                # ⚠️ THE SAME CALL THE HOURLY SWEEP MAKES. `repair_flows` is
                # idempotent and its publish sweep only retries flows that
                # predate the call (§234), so this is the retry that case was
                # written for — not a second implementation of it.
                await service.repair_flows(account)
                await db.commit()
            except Exception:  # noqa: BLE001 — one tenant must not stop the next
                log.exception(
                    "restaurant %s: publishing its drafts failed",
                    account.restaurant_id,
                )
        return len(waiting)

    async def _reap_abandoned(self, db) -> int:
        """Delete restaurants that were created, never paid and never connected.

        ⚠️ THIS PASS IS THE PRICE OF §124's ORDERING, AND IT IS NOT OPTIONAL.
        Onboarding used to be one atomic call, so an abandoned Embedded Signup
        popup left nothing behind. Payment is now a hard gate BEFORE the popup,
        which means the restaurant must exist before there is anything to
        charge for — so a rep who gets as far as the pay step and stops leaves a
        real row holding a UNIQUE, FROZEN SLUG. `restaurants.slug` cannot be
        edited after creation, so "deccan-dum-house" would be taken forever by a
        restaurant that never existed, and the second attempt would 409 on a
        name collision nobody could explain.

        ⚠️ THE CONDITIONS ARE DELIBERATELY NARROW, BECAUSE THIS DELETES.
        All four must hold:

            older than `ABANDONED_AFTER`
            no `whatsapp_accounts` row at all  (never reached Meta)
            a subscription that has collected NOTHING
            `accepts_orders` false             (never traded)

        A restaurant that paid and stalled at Meta is kept — that is a support
        conversation, not litter. A restaurant that connected is kept whatever
        its billing says, because §71.6. And a restaurant with any collected
        charge is kept forever, because deleting something somebody paid for is
        not a cleanup.

        It reuses `delete_restaurant`'s cascade tally rather than issuing its
        own DELETE, so there is one answer to "what does removing a restaurant
        destroy" instead of two that can drift.
        """
        from app.models import Subscription

        cutoff = datetime.now(UTC) - ABANDONED_AFTER
        rows = (
            (
                await db.execute(
                    select(Restaurant)
                    .join(Subscription, Subscription.restaurant_id == Restaurant.id)
                    .outerjoin(
                        WhatsAppAccount,
                        WhatsAppAccount.restaurant_id == Restaurant.id,
                    )
                    .where(
                        Restaurant.created_at < cutoff,
                        Restaurant.accepts_orders.is_(False),
                        WhatsAppAccount.id.is_(None),
                        Subscription.charges_collected == 0,
                    )
                    .limit(self._batch)
                )
            )
            .scalars()
            .all()
        )

        reaped = 0
        for restaurant in rows:
            # Named in full at WARNING, because a delete nobody can reconstruct
            # from the log is a delete nobody can argue with afterwards.
            log.warning(
                "reaping abandoned restaurant %s (%r, slug %r) created %s: "
                "never paid, never connected",
                restaurant.id,
                restaurant.name,
                restaurant.slug,
                restaurant.created_at,
            )
            await db.delete(restaurant)
            reaped += 1

        if reaped:
            await db.commit()
        return reaped
