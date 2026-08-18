"""Publishers — how an outbox row reaches Azure Event Hubs, or doesn't.

Two implementations behind one protocol:

`LogPublisher`   writes the envelope to the log. The default when no connection
                 string is configured, and what the offline test suite uses. The
                 suite has no network and no credentials today and should keep
                 that property — a messaging layer that can only be tested
                 against a live broker will not get tested.

`EventHubsPublisher`  the real one, over the **Kafka protocol**: Event Hubs
                 exposes a Kafka 1.0+ endpoint on port 9093, authenticated with
                 SASL_SSL / PLAIN where the username is the literal string
                 `$ConnectionString` and the password is the namespace
                 connection string. Requires the Standard tier — Basic has no
                 Kafka surface.

`aiokafka`, not `confluent-kafka`: this application is asyncio throughout, and
`confluent-kafka` is a synchronous C client that would need thread-pool
bridging. `azure-eventhub` is also rejected — it speaks AMQP, and the Kafka
protocol is the requirement.

**Unset configuration selects `LogPublisher` rather than failing.** That mirrors
how `diner_api_key` behaves and matters more here: a missing secret must never
be able to stop a restaurant taking orders. Publishing is a consequence of the
write, so it degrades on its own.
"""

from __future__ import annotations

import json
import logging
import ssl
from typing import Protocol

log = logging.getLogger("nokvo.events.publisher")

ORDERS_TOPIC = "nokvo.orders"


class PublishError(RuntimeError):
    """Publishing failed. The row stays pending and is retried."""


class Publisher(Protocol):
    async def start(self) -> None: ...
    async def stop(self) -> None: ...
    async def publish(self, topic: str, key: str, envelope: dict) -> None: ...


class LogPublisher:
    """Logs instead of publishing. Also records what it saw, for tests."""

    def __init__(self) -> None:
        self.published: list[tuple[str, str, dict]] = []

    async def start(self) -> None:
        log.info("LogPublisher active — events are logged, not sent to Event Hubs")

    async def stop(self) -> None:
        pass

    async def publish(self, topic: str, key: str, envelope: dict) -> None:
        self.published.append((topic, key, envelope))
        log.info(
            "[event] %s key=%s %s",
            topic,
            key,
            json.dumps(envelope, ensure_ascii=False)[:400],
        )


class EventHubsPublisher:
    """Kafka producer pointed at an Event Hubs namespace."""

    def __init__(self, connection_string: str, namespace: str | None = None) -> None:
        if not connection_string:
            raise ValueError("EventHubsPublisher needs a connection string")
        self._conn = connection_string
        self._bootstrap = f"{namespace or self._namespace_from(connection_string)}:9093"
        self._producer = None

    @staticmethod
    def _namespace_from(connection_string: str) -> str:
        """Pull the FQDN out of `Endpoint=sb://<ns>.servicebus.windows.net/;...`.

        Parsed rather than configured separately so the two cannot disagree —
        one secret, one source of truth for where events go.
        """
        for part in connection_string.split(";"):
            if part.lower().startswith("endpoint="):
                return (
                    part.split("=", 1)[1]
                    .replace("sb://", "")
                    .replace("https://", "")
                    .rstrip("/")
                )
        raise ValueError("connection string has no Endpoint= component")

    async def start(self) -> None:
        # Imported lazily: the offline suite must not need aiokafka installed to
        # import this module, and nothing imports the class unless configured.
        from aiokafka import AIOKafkaProducer

        # aiokafka requires the context explicitly for SASL_SSL; it will not
        # build a default one. Event Hubs presents a normal public certificate,
        # so the system trust store is exactly right — no custom CA, and
        # certificate verification stays on.
        self._producer = AIOKafkaProducer(
            bootstrap_servers=self._bootstrap,
            security_protocol="SASL_SSL",
            ssl_context=ssl.create_default_context(),
            sasl_mechanism="PLAIN",
            sasl_plain_username="$ConnectionString",
            sasl_plain_password=self._conn,
            value_serializer=lambda v: json.dumps(v, ensure_ascii=False).encode(),
            key_serializer=lambda k: k.encode() if k else None,
            # Durability over throughput: this is an order.
            acks="all",
            request_timeout_ms=20000,
            linger_ms=20,
        )
        await self._producer.start()
        log.info("Event Hubs producer connected to %s", self._bootstrap)

    async def stop(self) -> None:
        if self._producer is not None:
            await self._producer.stop()
            self._producer = None

    async def publish(self, topic: str, key: str, envelope: dict) -> None:
        if self._producer is None:
            raise PublishError("producer not started")
        try:
            # Awaiting the send is deliberate. Fire-and-forget would let the
            # relay mark a row published before the broker acknowledged it,
            # which reintroduces exactly the lost-event problem the outbox
            # exists to prevent.
            await self._producer.send_and_wait(topic, value=envelope, key=key)
        except Exception as exc:  # noqa: BLE001 — aiokafka raises many types
            raise PublishError(f"publish to {topic} failed: {exc}") from exc


def build_publisher(connection_string: str | None) -> Publisher:
    """Pick a publisher from configuration. Unset means log-only, never a crash."""
    if not connection_string:
        return LogPublisher()
    return EventHubsPublisher(connection_string)
