"""Draining paid campaigns to WhatsApp.

The fourth loop of this shape — `OutboxRelay`, `PreferenceProjector`,
`Notifier`, this — and it follows the same pattern: a bounded batch, backoff
when idle, registered with `register_loop` so a dead loop is a stale heartbeat
rather than an absent metric.

⚠️ **`Notification` COULD NOT BE REUSED, AND THAT IS NOT A NEAR MISS.** Its
`order_code` is required, its `event_key` is derived from an order transition,
and `Notifier` REFUSES anything outside Meta's 24-hour service window — which
is precisely what a marketing template exists to escape. Bending that loop to
carry campaigns would have meant making its window check conditional, and the
window check is the thing standing between this product and a policy violation.

FOUR RULES, AND EVERY ONE OF THEM IS ABOUT SOMETHING OTHER THAN THROUGHPUT.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.channels import payloads, registry
from app.channels.base import SendError
from app.core.config import settings
from app.core.observability import beat, capture_loop_error, register_loop
from app.marketing import campaigns as campaign_service
from app.marketing.templates import BY_KEY
from app.messaging import gate
from app.models.campaign import (
    Campaign,
    CampaignRecipient,
    CampaignStatus,
    RecipientStatus,
)
from app.models.marketing_consent import MarketingConsent
from app.models.restaurant import Restaurant

log = logging.getLogger("nokvo.marketing.sender")

#: Campaigns this loop will pick up.
WORKING = (CampaignStatus.paid, CampaignStatus.sending)

#: How many campaigns one tick may work on. Bounded so a tick stays short, and
#: greater than one so a paused campaign cannot block the ones behind it.
MAX_CAMPAIGNS_PER_TICK = 5


#: The longest one tick may take before it is abandoned. See `_run` — this
#: exists because a tick that never returns is indistinguishable from a
#: dead process, and cost ten hours of unsent campaigns on 2026-09-23.
TICK_BUDGET_SECONDS = 90.0


class CampaignSender:
    def __init__(
        self,
        session_factory: async_sessionmaker,
        channel=None,
        *,
        idle_seconds: float = 5.0,
    ) -> None:
        self._sessions = session_factory
        #: Overrides per-tenant resolution for every row. A test seam only; in
        #: production each campaign is sent by its own restaurant's provider.
        self._channel = channel
        self._idle = idle_seconds
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self.sent_count = 0
        self.skipped_count = 0
        self.failed_count = 0

    # ------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        self._stopping.clear()
        register_loop("campaign-sender", 60.0)
        self._task = asyncio.create_task(self._run(), name="campaign-sender")
        log.info("campaign sender started")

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
            "campaign sender stopped (sent=%d skipped=%d failed=%d)",
            self.sent_count, self.skipped_count, self.failed_count,
        )

    async def _run(self) -> None:
        while not self._stopping.is_set():
            try:
                # ⚠️ A TICK IS BOUNDED, AND THIS IS THE LESSON FROM AN OUTAGE.
                # On 2026-09-23 this loop stopped beating for ten hours: no
                # exception, no log line, no alert — `drain_once` simply never
                # returned, and because the heartbeat is recorded AFTER the
                # tick, a hang and a dead process are indistinguishable from
                # outside. Campaigns stopped sending and the only symptom was
                # `/ready` going 503, which nobody reads until a deploy fails
                # on it.
                #
                # The root cause was never found, and that is exactly why this
                # is here: a loop that can hang forever on any one of a dozen
                # awaits needs a bound more than it needs a diagnosis of which
                # await it was. A tick that overruns is now a logged error, a
                # counted loop failure and a retry — the same treatment any
                # other exception gets — instead of permanent silence.
                #
                # Ninety seconds: comfortably longer than a full batch of sends
                # with their own client timeouts, and comfortably shorter than
                # the three-interval staleness window that fails readiness.
                async with asyncio.timeout(TICK_BUDGET_SECONDS):
                    done = await self.drain_once()
            except asyncio.CancelledError:
                raise
            except TimeoutError:
                # ⚠️ NAMED SEPARATELY FROM THE CATCH-ALL BELOW so it reads as
                # what it is in the log. A tick that overran is a different
                # fault from a tick that raised, and the two want different
                # investigations.
                log.error(
                    "campaign sender tick exceeded %ss and was abandoned; "
                    "the batch it was mid-way through stays claimed until the "
                    "next tick re-reads it",
                    TICK_BUDGET_SECONDS,
                )
                capture_loop_error("campaign-sender")
                done = 0
            except Exception:  # noqa: BLE001 — outlive any error
                log.exception("campaign sender tick failed")
                capture_loop_error("campaign-sender")
                done = 0
            beat("campaign-sender")
            if done == 0:
                try:
                    await asyncio.wait_for(
                        self._stopping.wait(), timeout=self._idle
                    )
                except TimeoutError:
                    pass

    # ---------------------------------------------------------------- a tick
    async def drain_once(self) -> int:
        """Send a batch for each working campaign this tick can claim.

        ⚠️ **BOTH SELECTS ARE `FOR UPDATE SKIP LOCKED`, AND THAT IS NOT
        DECORATION.** `backend/Dockerfile` runs `--workers 2` and says why that
        is safe: *"every background loop is now guarded by an advisory lock or
        SKIP LOCKED"*. Without it both workers read the same campaign, read the
        same pending recipients, and send — so **every diner gets the message
        twice and the restaurant paid for one**. `messaging/notifier.py` and
        `taste/projector.py` take the same lock for the same reason. SQLAlchemy
        omits the clause on SQLite, which is why the suite still runs.

        ⚠️ **AND IT WALKS SEVERAL CAMPAIGNS, NOT THE OLDEST ONE.** A single
        `LIMIT 1` made rule 2 fatal: a campaign whose restaurant has the bot
        switched off returns without sending, the next tick selects the SAME
        campaign, and every other restaurant's campaigns wait behind it
        forever. Pausing one must not pause the platform.
        """
        sent = 0
        async with self._sessions() as db:
            candidates = list(
                (
                    await db.execute(
                        select(Campaign)
                        .where(Campaign.status.in_(WORKING))
                        .order_by(Campaign.id)
                        .limit(MAX_CAMPAIGNS_PER_TICK)
                        .with_for_update(skip_locked=True)
                    )
                ).scalars()
            )
            for campaign in candidates:
                sent += await self._campaign(db, campaign)
            await db.commit()
        return sent

    async def _campaign(self, db, campaign) -> int:
        """One batch for one campaign. Returns how many were sent."""
        shape = BY_KEY.get(campaign.shape_key)
        restaurant = await db.get(Restaurant, campaign.restaurant_id)
        if shape is None or restaurant is None:
            # A retired shape or a vanished restaurant. Nothing can be sent and
            # nothing should be retried; settling credits every recipient.
            campaign.last_error = "the message type is no longer available"
            await self._finish(db, campaign)
            return 0

        # ---- rule 2: the restaurant's own switch applies to campaigns too
        #
        # ⚠️ AN OWNER WHO TURNED THE BOT OFF HAS TAKEN THEIR WHATSAPP BACK, and
        # a campaign talking over them is exactly what that switch exists to
        # stop. Not a skip — the messages stay `pending` and the campaign
        # resumes when the switch comes back, because they are paid for and the
        # owner did not ask for a refund. Checked BEFORE the status moves to
        # `sending`, so a paused campaign does not sit in a state that claims
        # work is under way.
        if not await gate.bot_enabled(db, campaign.restaurant_id):
            log.info(
                "campaign %s paused: the bot is switched off for restaurant %s",
                campaign.id, campaign.restaurant_id,
            )
            return 0

        if campaign.status is CampaignStatus.paid:
            campaign.status = CampaignStatus.sending
            campaign.started_at = datetime.now(UTC)

        batch = list(
            (
                await db.execute(
                    select(CampaignRecipient)
                    .where(
                        CampaignRecipient.campaign_id == campaign.id,
                        CampaignRecipient.status == RecipientStatus.pending,
                    )
                    .order_by(CampaignRecipient.id)
                    .limit(max(1, settings.marketing_send_batch))
                    .with_for_update(skip_locked=True)
                )
            ).scalars()
        )
        if not batch:
            await self._finish(db, campaign)
            return 0

        channel = self._channel or await registry.provider_for(
            db, campaign.restaurant_id
        )

        sent = 0
        for recipient in batch:
            outcome = await self._one(
                db, campaign, shape, restaurant, channel, recipient
            )
            if outcome is RecipientStatus.sent:
                sent += 1
        return sent

    async def _claim(self, db, recipient) -> bool:
        """Take this recipient, or report that somebody else already has.

        ⚠️ **A COMPARE-AND-SWAP, BECAUSE THE ROW LOCK IS A POSTGRES FEATURE.**
        `FOR UPDATE SKIP LOCKED` is silently omitted on SQLite and on anything
        else that does not implement it, which would leave a double send
        guarded by nothing at all. This `UPDATE … WHERE status = 'pending'`
        touches one row or zero on every dialect there is, and the rowcount is
        the answer. `cart/idempotency.py` claims inbound messages the same way.
        """
        claimed = await db.execute(
            update(CampaignRecipient)
            .where(
                CampaignRecipient.id == recipient.id,
                CampaignRecipient.status == RecipientStatus.pending,
            )
            .values(status=RecipientStatus.sending)
            .execution_options(synchronize_session=False)
        )
        return bool(claimed.rowcount)

    async def _one(
        self, db, campaign, shape, restaurant, channel, recipient
    ) -> RecipientStatus | None:
        """Send to one diner, or record why not. None means somebody else has it."""
        if not await self._claim(db, recipient):
            return None
        # ---- rule 1: consent is re-checked at SEND time, not trusted from the
        # freeze.
        #
        # ⚠️ THE SNAPSHOT IS A PRICE, NOT A PERMISSION. A diner who replied STOP
        # between payment and send has withdrawn consent, and the fact that a
        # restaurant has already paid for their message does not buy it back.
        # Credited, not sent.
        if not await _may_send(db, campaign.restaurant_id, recipient.wa_id):
            recipient.status = RecipientStatus.skipped_opted_out
            campaign.skipped_count += 1
            self.skipped_count += 1
            return recipient.status

        # ---- rule 3: the owner is not talking to this diner by hand
        if await gate.paused(db, campaign.restaurant_id, recipient.wa_id):
            recipient.status = RecipientStatus.skipped_capped
            recipient.error = "the owner was answering this diner by hand"
            campaign.skipped_count += 1
            self.skipped_count += 1
            return recipient.status

        # ---- rule 4: the frequency cap, which protects the WABA
        #
        # ⚠️ THE QUALITY RATING IS NOT THIS CAMPAIGN'S TO SPEND. A diner who
        # gets too many promotions blocks the number; enough blocks downgrade
        # the messaging tier, and that tier is shared with ordering, sign-in
        # codes and order updates. One restaurant's enthusiasm would be paid
        # for by every diner on the platform.
        if await _over_cap(db, campaign.restaurant_id, recipient.wa_id, campaign.id):
            recipient.status = RecipientStatus.skipped_capped
            recipient.error = "already had the maximum promotions this week"
            campaign.skipped_count += 1
            self.skipped_count += 1
            return recipient.status

        payload = payloads.marketing_template(
            recipient.wa_id,
            shape.template_name,
            diner_name=recipient.name,
            restaurant_name=restaurant.name,
            message=campaign.message,
        )
        try:
            message_id = await channel.send(payload)
        except SendError as exc:
            # ⚠️ NOT RETRIED. A template send that Meta refuses fails for a
            # reason that will still be true in five minutes — a paused
            # template, a number that cannot receive, a quality block — and
            # retrying spends the restaurant's money on the same refusal. It is
            # credited instead, which is the honest outcome of a message that
            # never arrived.
            recipient.status = RecipientStatus.failed
            recipient.error = str(exc)[:300]
            campaign.failed_count += 1
            campaign.last_error = str(exc)[:300]
            self.failed_count += 1
            return recipient.status

        recipient.status = RecipientStatus.sent
        recipient.provider_message_id = message_id
        recipient.sent_at = datetime.now(UTC)
        campaign.sent_count += 1
        self.sent_count += 1
        return recipient.status

    async def _finish(self, db, campaign) -> None:
        """Every recipient is terminal. Settle the credit and close it.

        ⚠️ AN ABANDONED CLAIM BECOMES A FAILURE, NOT A GAP. A worker that died
        between claiming a row and resolving it leaves `sending` behind, and
        `sending` is in neither the sent counts nor `REFUNDABLE` — so without
        this the restaurant would have paid for a message that is in no column
        at all. Credited, because nobody can prove it was delivered.
        """
        abandoned = await db.execute(
            update(CampaignRecipient)
            .where(
                CampaignRecipient.campaign_id == campaign.id,
                CampaignRecipient.status == RecipientStatus.sending,
            )
            .values(
                status=RecipientStatus.failed,
                error="a worker stopped while sending this one",
            )
            .execution_options(synchronize_session=False)
        )
        if abandoned.rowcount:
            campaign.failed_count += abandoned.rowcount
            log.warning(
                "campaign %s had %d abandoned claims; crediting them",
                campaign.id, abandoned.rowcount,
            )
        await campaign_service.settle(db, campaign)
        log.info(
            "campaign %s finished: sent=%d skipped=%d failed=%d credited=%d",
            campaign.id, campaign.sent_count, campaign.skipped_count,
            campaign.failed_count, campaign.credited_paise,
        )


async def _may_send(db, restaurant_id: int, wa_id: str) -> bool:
    """Consent, asked again at the last possible moment.

    ⚠️ IT ASKS `may_be_marketed_to` RATHER THAN RESTATING IT. This used to spell
    the rule out a third time — once here, once in `audience.py`'s SQL, once on
    the model as a property nothing called. Three copies of the one rule that
    must never drift, with the authoritative-looking one dead.
    """
    row = (
        await db.execute(
            select(MarketingConsent).where(
                MarketingConsent.restaurant_id == restaurant_id,
                MarketingConsent.wa_id == wa_id,
            )
        )
    ).scalar_one_or_none()
    return bool(row and row.may_be_marketed_to)


async def _over_cap(db, restaurant_id: int, wa_id: str, exclude_campaign: int) -> bool:
    """Has this diner already had their week's promotions from this restaurant?

    Counts SENT rows on this restaurant's other campaigns in the last seven
    days. The current campaign is excluded because a diner appears on it once
    by construction — `uq_campaign_recipient` — so counting it would make the
    cap off by one against itself.
    """
    since = datetime.now(UTC) - timedelta(days=7)
    count = (
        await db.execute(
            select(func.count(CampaignRecipient.id))
            .join(Campaign, Campaign.id == CampaignRecipient.campaign_id)
            .where(
                Campaign.restaurant_id == restaurant_id,
                Campaign.id != exclude_campaign,
                CampaignRecipient.wa_id == wa_id,
                CampaignRecipient.status == RecipientStatus.sent,
                CampaignRecipient.sent_at >= since,
            )
        )
    ).scalar_one()
    return int(count) >= max(1, settings.marketing_max_per_diner_per_week)
