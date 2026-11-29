"""Message bus abstraction: in-memory (tests, local) and Kafka/Redpanda (aiokafka)."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from typing import Any, Protocol

from pydantic import BaseModel


class Bus(Protocol):
    """Publish/consume JSON messages."""

    async def publish(self, topic: str, key: str, message: BaseModel) -> None:
        """Publish a message keyed by ``key`` (patient ref → per-patient ordering)."""
        ...

    def consume(self, topics: list[str]) -> AsyncIterator[tuple[str, str]]:
        """Yield (topic, raw JSON) pairs."""
        ...


class InMemoryBus:
    """Single-process bus."""

    def __init__(self) -> None:
        self.queue: asyncio.Queue[tuple[str, str]] = asyncio.Queue()
        self.published: list[tuple[str, str, str]] = []

    async def publish(self, topic: str, key: str, message: BaseModel) -> None:
        """Record and enqueue."""
        raw = message.model_dump_json()
        self.published.append((topic, key, raw))
        await self.queue.put((topic, raw))

    async def consume(self, topics: list[str]) -> AsyncIterator[tuple[str, str]]:
        """Yield queued messages for ``topics`` until cancelled."""
        while True:
            topic, raw = await self.queue.get()
            if topic in topics:
                yield topic, raw


class KafkaBus:  # pragma: no cover - exercised against a broker in Phase 8 integration
    """aiokafka adapter: idempotent producer, consumer group with manual commits after handling."""

    def __init__(self, bootstrap: str, group_id: str) -> None:
        self._bootstrap = bootstrap
        self._group = group_id
        self._producer: Any = None

    async def publish(self, topic: str, key: str, message: BaseModel) -> None:
        """Send with acks=all, idempotence on."""
        from aiokafka import AIOKafkaProducer  # noqa: PLC0415

        if self._producer is None:
            self._producer = AIOKafkaProducer(bootstrap_servers=self._bootstrap, enable_idempotence=True, acks="all")
            await self._producer.start()
        await self._producer.send_and_wait(topic, message.model_dump_json().encode(), key=key.encode())

    async def consume(self, topics: list[str]) -> AsyncIterator[tuple[str, str]]:
        """Commit only after the handler returns (at-least-once; handlers are idempotent)."""
        from aiokafka import AIOKafkaConsumer  # noqa: PLC0415

        consumer = AIOKafkaConsumer(
            *topics,
            bootstrap_servers=self._bootstrap,
            group_id=self._group,
            enable_auto_commit=False,
            auto_offset_reset="earliest",
        )
        await consumer.start()
        try:
            async for msg in consumer:
                yield msg.topic, msg.value.decode()
                await consumer.commit()
        finally:
            await consumer.stop()
