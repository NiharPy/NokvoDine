"""Order event consumer — the read side, and proof the loop actually closes.

Reads `nokvo.orders` over the Kafka protocol and projects each event into
`order_event_log`. Modest on purpose: the value is not the projection, it is
that producing, transporting and consuming are all exercised, so SASL, TLS,
partition keys and dedup are proven rather than assumed.

**Dedup is a unique constraint, not a lookup.** The outbox guarantees
at-least-once, so the same event will arrive twice eventually — a relay can
publish and crash before marking the row. `order_event_log.event_id` is UNIQUE
and the second insert simply fails. Checking first would leave the usual
check-then-act window between two consumer instances.

Offsets are committed **after** the projection is written. Committing first
would mean a crash in between loses the event permanently; this ordering means
a crash re-delivers it, which dedup already handles. At-least-once end to end.

Runs standalone (`python -m app.events.consumer`) rather than inside the API:
a consumer that shares a process with the request path competes with it for the
event loop, and it is the component most likely to want separate scaling.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import signal
import ssl

from sqlalchemy.exc import IntegrityError

from app.core.db import SessionLocal
from app.events.publisher import ORDERS_TOPIC, EventHubsPublisher
from app.models.outbox import OrderEventLog

log = logging.getLogger("nokvo.events.consumer")

# Event Hubs calls these consumer groups too; $Default always exists.
CONSUMER_GROUP = os.environ.get("NOKVO_CONSUMER_GROUP", "$Default")


class OrderEventConsumer:
    def __init__(self, connection_string: str, topic: str = ORDERS_TOPIC) -> None:
        if not connection_string:
            raise ValueError("consumer needs an Event Hubs connection string")
        self._conn = connection_string
        self._bootstrap = (
            f"{EventHubsPublisher._namespace_from(connection_string)}:9093"
        )
        self._topic = topic
        self._consumer = None
        self.projected = 0
        self.duplicates = 0

    async def start(self) -> None:
        from aiokafka import AIOKafkaConsumer

        self._consumer = AIOKafkaConsumer(
            self._topic,
            bootstrap_servers=self._bootstrap,
            security_protocol="SASL_SSL",
            ssl_context=ssl.create_default_context(),
            sasl_mechanism="PLAIN",
            sasl_plain_username="$ConnectionString",
            sasl_plain_password=self._conn,
            group_id=CONSUMER_GROUP,
            # Manual commits: the offset must move only after the projection is
            # durable, or a crash between the two loses the event.
            enable_auto_commit=False,
            auto_offset_reset="earliest",
            value_deserializer=lambda v: json.loads(v.decode()),
        )
        await self._consumer.start()
        log.info("consumer connected to %s topic=%s", self._bootstrap, self._topic)

    async def stop(self) -> None:
        if self._consumer is not None:
            await self._consumer.stop()
            self._consumer = None

    async def handle(self, envelope: dict) -> bool:
        """Project one event. Returns False if it was a duplicate."""
        payload = envelope.get("payload") or {}
        row = OrderEventLog(
            event_id=envelope["event_id"],
            event_type=envelope["event_type"],
            restaurant_id=envelope.get("restaurant_id"),
            order_code=payload.get("order_code") or envelope.get("aggregate_id") or "?",
            status=payload.get("status"),
            total_paise=payload.get("total_paise"),
            item_count=payload.get("item_count"),
            payload=payload,
            occurred_at=None,  # parsed below only if present and valid
        )
        occurred = envelope.get("occurred_at")
        if occurred:
            from datetime import datetime

            try:
                row.occurred_at = datetime.fromisoformat(occurred)
            except ValueError:
                # A malformed timestamp is not a reason to drop a real order
                # event; the rest of the record is still worth having.
                log.warning("unparseable occurred_at %r", occurred)

        async with SessionLocal() as db:
            db.add(row)
            try:
                await db.commit()
            except IntegrityError:
                await db.rollback()
                self.duplicates += 1
                log.info("duplicate event %s ignored", envelope.get("event_id"))
                return False
        self.projected += 1
        log.info(
            "projected %s for %s", envelope["event_type"], row.order_code
        )
        return True

    async def run(self, stop: asyncio.Event | None = None) -> None:
        stop = stop or asyncio.Event()
        try:
            while not stop.is_set():
                batch = await self._consumer.getmany(timeout_ms=1000, max_records=50)
                for _partition, messages in batch.items():
                    for message in messages:
                        try:
                            await self.handle(message.value)
                        except Exception:  # noqa: BLE001
                            # Do NOT commit past a message we failed to project;
                            # re-reading it is the recovery path.
                            log.exception("failed to project %r", message.value)
                            raise
                if batch:
                    await self._consumer.commit()
        finally:
            await self.stop()


async def main() -> int:
    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s"
    )
    connection_string = os.environ.get("EVENT_HUBS_LISTEN_CONNECTION_STRING") or ""
    if not connection_string:
        print(
            "EVENT_HUBS_LISTEN_CONNECTION_STRING is unset — nothing to consume.\n"
            "Read it from Key Vault: az keyvault secret show --vault-name "
            "nokvo-dine-kv-82cdcc -n event-hubs-listen-connection-string"
        )
        return 1

    consumer = OrderEventConsumer(connection_string)
    await consumer.start()

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(sig, stop.set)

    print(f"consuming {ORDERS_TOPIC} as {CONSUMER_GROUP} — ctrl-c to stop")
    await consumer.run(stop)
    print(f"projected={consumer.projected} duplicates={consumer.duplicates}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
