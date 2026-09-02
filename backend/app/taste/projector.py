"""Drains `preference_signals` into the graph, off the reply path.

WHY THIS IS ASYNCHRONOUS AND NOT INLINE

The WhatsApp path already costs a classifier call at ~1.9s p50 plus a composer
call. Extracting preferences inline would add a third model round-trip to every
message, to produce data nobody is waiting for. Worse, it would couple a
diner's reply to the extractor being healthy — a component whose only job is to
make future replies slightly better.

So producers enqueue in the transaction they are already committing, and this
drains afterwards. Same shape as `OutboxRelay`, same reasons: a signal is a
consequence of a state change, never a precondition for it.

**Rows are marked processed, never deleted.** See `PreferenceSignal`. The log is
the only record of individual evidence — the edges hold a collapsed sum — so
deleting it would make the extractor un-rerunnable and the collaborative phase
unbootstrappable.

Order and cart signals need no model at all: the dish already carries its taste
edges from `MenuTasteMapper`, so projecting an order is a join, not an
inference. Only free-text statements reach the extractor, which is why it is
injected rather than constructed here — the offline suite runs the whole
projector with a stub and stays network-free.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import UTC, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.core.observability import beat, capture_loop_error, register_loop
from app.models.taste import (
    MenuItemTasteEdge,
    Polarity,
    PreferenceSignal,
    SignalStatus,
)
from app.taste.graph import SOURCE_WEIGHTS, get_or_create_diner, record
from app.taste.vocabulary import resolve

log = logging.getLogger("nokvo.taste.projector")

# A signal that keeps failing is parked rather than retried forever, and parked
# rather than dropped: `failed` rows are still the evidence a re-run needs.
MAX_ATTEMPTS = 5

# An order of six dishes should not write six times the belief of an order of
# one. Beyond this many items the per-item weight is scaled down, so a large
# family order does not overwrite a diner's own taste profile.
SOFT_ITEM_CAP = 4


class PreferenceProjector:
    def __init__(
        self,
        session_factory: async_sessionmaker,
        extractor=None,  # noqa: ANN001 — see `app/taste/extract.py` for the protocol
        *,
        batch_size: int = 50,
        idle_seconds: float = 5.0,
    ) -> None:
        self._sessions = session_factory
        self._extractor = extractor
        self._batch = batch_size
        self._idle = idle_seconds
        self._task: asyncio.Task | None = None
        self._stopping = asyncio.Event()
        self.projected_count = 0
        self.empty_count = 0
        self.failed_count = 0

    # ------------------------------------------------------------- lifecycle
    async def start(self) -> None:
        self._stopping.clear()
        # Declared BEFORE the task exists, so a loop that dies on its
        # first tick is a STALE heartbeat rather than an absent metric —
        # an alert cannot fire on a series that was never created.
        register_loop("taste_projector", 30.0)
        self._task = asyncio.create_task(self._run(), name="preference-projector")
        log.info("preference projector started")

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
            "preference projector stopped (projected=%d empty=%d failed=%d)",
            self.projected_count, self.empty_count, self.failed_count,
        )

    async def _run(self) -> None:
        backoff = self._idle
        while not self._stopping.is_set():
            try:
                done = await self.drain_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001 — outlive any error
                log.exception("projector tick failed")
                # Counted, and reported to Sentry at most once an hour for this
                # loop. See `capture_loop_error` on why the rate limit matters.
                capture_loop_error("taste_projector", exc)
                done = 0
            finally:
                # ⚠️ `finally`, SO A TICK THAT RAISED STILL COUNTS AS ALIVE.
                # The heartbeat answers "is this loop running", not "is it
                # succeeding" — a loop catching an error every tick is very
                # much still running, and `nokvo_loop_errors_total` is what
                # says it is unhappy. Conflating the two would hide a dead
                # loop behind a healthy-looking error rate, or the reverse.
                beat("taste_projector")

            if done:
                backoff = self._idle
                continue
            await asyncio.sleep(min(backoff, 60.0))
            backoff = min(backoff * 1.5, 60.0)

    # ------------------------------------------------------------------ work
    async def drain_once(self) -> int:
        """Project one batch. Returns how many signals were handled.

        Public so tests drive it deterministically instead of racing a loop —
        the same affordance `OutboxRelay.drain_once` provides.
        """
        async with self._sessions() as db:
            rows = (
                (
                    await db.execute(
                        select(PreferenceSignal)
                        .where(PreferenceSignal.status == SignalStatus.pending)
                        .order_by(PreferenceSignal.id)
                        .limit(self._batch)
                        .with_for_update(skip_locked=True)
                    )
                )
                .scalars()
                .all()
            )
            if not rows:
                return 0

            handled = 0
            for signal in rows:
                try:
                    written = await self._apply(db, signal)
                except Exception as exc:  # noqa: BLE001
                    # One malformed signal must not stop the batch. It is parked
                    # with its error and the rest keep flowing.
                    signal.attempts += 1
                    signal.last_error = str(exc)[:500]
                    if signal.attempts >= MAX_ATTEMPTS:
                        signal.status = SignalStatus.failed
                        self.failed_count += 1
                        log.error(
                            "signal %s giving up after %d attempts: %s",
                            signal.event_id, signal.attempts, exc,
                        )
                    else:
                        log.warning("signal %s failed: %s", signal.event_id, exc)
                    continue

                signal.status = (
                    SignalStatus.processed if written else SignalStatus.empty
                )
                signal.processed_at = datetime.now(UTC)
                if written:
                    self.projected_count += 1
                else:
                    self.empty_count += 1
                handled += 1

            await db.commit()
            return handled

    async def _apply(self, db, signal: PreferenceSignal) -> int:
        """Fold one signal into the graph. Returns how many edges it touched."""
        mapping = SOURCE_WEIGHTS.get(signal.event_type)
        if mapping is None:
            log.debug("no weighting for %r; ignoring", signal.event_type)
            return 0
        polarity, source_weight = mapping

        diner = await get_or_create_diner(db, signal.diner_wa_id)
        payload = signal.payload or {}

        if signal.event_type.startswith("signal.stated"):
            return await self._apply_stated(
                db, signal, diner.id, polarity, source_weight, payload
            )
        return await self._apply_items(
            db, signal, diner.id, polarity, source_weight, payload
        )

    async def _apply_items(
        self, db, signal, diner_id, polarity, source_weight, payload
    ) -> int:
        """An order or cart change: the dishes already carry their own edges.

        No model involved. `MenuTasteMapper` mapped the dish into the shared
        vocabulary when the menu was published, so this is a join — which is why
        revealed preference is both the strongest signal and the cheapest.
        """
        item_ids = [int(i) for i in payload.get("menu_item_ids") or []]
        if not item_ids:
            return 0

        edges = (
            (
                await db.execute(
                    # ⚠️ SCOPED EXPLICITLY, THOUGH THE IDS ALREADY COME FROM
                    # THIS RESTAURANT'S OWN SIGNAL. The safety was implicit —
                    # true by where the ids originated rather than by anything
                    # this query said — and implicit tenancy is the pattern a
                    # later reader copies somewhere it is not true.
                    # `app/taste/analytics.py` is the second reader of these
                    # rows and states its scope in every query; so does this.
                    select(MenuItemTasteEdge).where(
                        MenuItemTasteEdge.menu_item_id.in_(item_ids),
                        MenuItemTasteEdge.restaurant_id == signal.restaurant_id,
                    )
                )
            )
            .scalars()
            .all()
        )
        if not edges:
            return 0

        # Damp large orders so a party order does not shout down a diner's own
        # taste. Square-root rather than a hard cap: six dishes should still
        # count for more than one, just not for six times as much.
        scale = min(1.0, (SOFT_ITEM_CAP / len(item_ids)) ** 0.5)

        written = 0
        for edge in edges:
            await record(
                db,
                diner_id=diner_id,
                node_key=edge.node_key,
                polarity=polarity,
                weight=source_weight * edge.weight * scale,
                restaurant_id=signal.restaurant_id,
                stated=False,
                observed_at=signal.occurred_at,
            )
            written += 1
        return written

    async def _apply_stated(
        self, db, signal, diner_id, polarity, source_weight, payload
    ) -> int:
        """A free-text statement: "I'm vegetarian", "no mushroom please".

        `nodes` may already be present (a deterministic caller resolved them),
        otherwise the extractor is asked. Either way every key goes through
        `resolve()` before it is written, so an extractor that hallucinates a
        concept produces nothing rather than a wrong durable belief.
        """
        proposed: list[dict] = list(payload.get("nodes") or [])
        if not proposed and self._extractor is not None:
            text = payload.get("message") or ""
            if text:
                proposed = await self._extractor.extract(
                    text, language=payload.get("language") or "en"
                )

        written = 0
        for item in proposed:
            key = resolve(str(item.get("node", "")))
            if key is None:
                log.debug("dropping out-of-vocabulary proposal %r", item.get("node"))
                continue
            item_polarity = (
                Polarity.avoids
                if str(item.get("polarity", "")) == "avoids"
                else polarity
            )
            confidence = float(item.get("confidence", 1.0))
            await record(
                db,
                diner_id=diner_id,
                node_key=key,
                polarity=item_polarity,
                weight=source_weight * max(0.0, min(confidence, 1.0)),
                restaurant_id=signal.restaurant_id,
                # The diner said it. This is what lets a single mention count —
                # see MIN_EVIDENCE_STATED.
                stated=True,
                observed_at=signal.occurred_at,
            )
            written += 1
        return written
