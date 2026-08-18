"""Durable webhook idempotency.

Replaces `webhook.py`'s in-memory `_seen` OrderedDict. That structure is
correctly written for one process — it locks, and it bounds its size — and is
useless the moment there is a restart or a second replica, which is exactly when
WhatsApp's retries matter. A redelivered "add 2 biryanis" applied twice puts
four in the cart.

The mechanism is a unique constraint, not a lookup. `claim()` does not check
whether a row exists and then insert; it inserts and lets the database refuse.
That distinction is the whole point: two replicas processing the same retry
simultaneously both pass a check-then-act, and exactly one wins an INSERT.

Claiming is its own transaction, committed before the handler runs. A message is
therefore marked `received` even if the handler later crashes, which is
deliberate: an unknown-outcome delivery must not be silently retried into a
double mutation. It is left as evidence at `received` for an operator, and
`stale_claims()` finds them.
"""

from __future__ import annotations

import logging
from datetime import UTC, datetime, timedelta

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.messaging import MessageStatus, ProcessedMessage

log = logging.getLogger("nokvo.idempotency")


class IdempotencyGuard:
    def __init__(self, db: AsyncSession) -> None:
        self._db = db

    async def claim(
        self,
        provider_message_id: str,
        restaurant_id: int | None = None,
        diner_wa_id: str | None = None,
    ) -> bool:
        """Try to become the one delivery that processes this message.

        True  — this caller owns it and must run the handler.
        False — someone already claimed it; do nothing at all.
        """
        if not provider_message_id:
            # No id means no way to dedupe. Refusing is safer than processing:
            # a malformed payload should not be able to bypass the guard.
            log.warning("delivery with no provider_message_id, refusing to process")
            return False

        record = ProcessedMessage(
            provider_message_id=provider_message_id,
            restaurant_id=restaurant_id,
            diner_wa_id=diner_wa_id,
            status=MessageStatus.received,
        )

        # SAVEPOINT rather than a plain add/commit. A duplicate is the *expected*
        # path here, and a session-wide `rollback()` on the resulting
        # IntegrityError expires every object the caller is holding — the next
        # attribute access then tries to lazy-load outside the async context and
        # raises MissingGreenlet. Rolling back only the savepoint keeps the
        # constraint as the arbiter without wrecking the caller's session.
        savepoint = await self._db.begin_nested()
        self._db.add(record)
        try:
            await savepoint.commit()
        except IntegrityError:
            await savepoint.rollback()
            log.info("duplicate delivery %s ignored", provider_message_id)
            return False

        await self._db.commit()
        return True

    async def complete(
        self, provider_message_id: str, status: MessageStatus = MessageStatus.processed
    ) -> None:
        record = await self._get(provider_message_id)
        if record is None:  # pragma: no cover — only if claim() was skipped
            return
        record.status = status
        record.processed_at = datetime.now(UTC)
        await self._db.commit()

    async def fail(self, provider_message_id: str, error: str) -> None:
        """Record a handler failure without releasing the claim.

        The claim stays: whatever the handler did before it failed may have
        mutated the cart, and re-running it on the next retry could double that.
        A human decides, with `error` to go on.
        """
        record = await self._get(provider_message_id)
        if record is None:  # pragma: no cover
            return
        record.status = MessageStatus.failed
        record.error = error[:500]
        record.processed_at = datetime.now(UTC)
        await self._db.commit()

    async def stale_claims(self, older_than_minutes: int = 5) -> list[ProcessedMessage]:
        """Deliveries claimed but never completed — a crash mid-handler.

        Operational visibility, not automatic recovery: retrying these is the
        thing that could double a mutation, so it stays a decision.
        """
        cutoff = datetime.now(UTC) - timedelta(minutes=older_than_minutes)
        return list(
            (
                await self._db.execute(
                    select(ProcessedMessage).where(
                        ProcessedMessage.status == MessageStatus.received,
                        ProcessedMessage.received_at < cutoff,
                    )
                )
            )
            .scalars()
            .all()
        )

    async def _get(self, provider_message_id: str) -> ProcessedMessage | None:
        return (
            await self._db.execute(
                select(ProcessedMessage).where(
                    ProcessedMessage.provider_message_id == provider_message_id
                )
            )
        ).scalar_one_or_none()
