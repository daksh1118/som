"""Key-value cache abstraction (Redis in deployment, in-memory for tests and local dev).

Keys never contain raw identifiers. Callers pass a pseudonymised patient key (see
:func:`context_key`). Values are JSON strings.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Protocol

from redis.asyncio import Redis
from redis.asyncio.retry import Retry
from redis.backoff import NoBackoff

from services.common.breaker import CircuitBreaker
from services.common.config import RedisSettings
from services.common.hashing import pseudonymise


class Cache(Protocol):
    """Minimal async cache API."""

    async def get(self, key: str) -> str | None:
        """Value or None."""
        ...

    async def set(self, key: str, value: str, ttl_s: int) -> None:
        """Set with expiry."""
        ...

    async def set_if_absent(self, key: str, value: str, ttl_s: int) -> bool:
        """Atomic set-if-not-exists; True if this call set it."""
        ...

    async def delete(self, key: str) -> None:
        """Remove a key."""
        ...


class InMemoryCache:
    """Process-local cache with TTL (tests, local development)."""

    def __init__(self) -> None:
        self._data: dict[str, tuple[float, str]] = {}

    def _live(self, key: str) -> str | None:
        item = self._data.get(key)
        if item is None:
            return None
        if item[0] < time.monotonic():
            del self._data[key]
            return None
        return item[1]

    async def get(self, key: str) -> str | None:
        """Value or None."""
        return self._live(key)

    async def set(self, key: str, value: str, ttl_s: int) -> None:
        """Set with expiry."""
        self._data[key] = (time.monotonic() + ttl_s, value)

    async def set_if_absent(self, key: str, value: str, ttl_s: int) -> bool:
        """Atomic in a single event loop."""
        if self._live(key) is not None:
            return False
        await self.set(key, value, ttl_s)
        return True

    async def delete(self, key: str) -> None:
        """Remove a key."""
        self._data.pop(key, None)


class CacheUnavailableError(ConnectionError):
    """The cache is down (or its circuit breaker is open). Callers bypass the cache."""


def redis_client(settings: RedisSettings) -> Redis:
    """Redis client with bounded connect/command timeouts and no retries (the breaker handles outages)."""
    return Redis.from_url(
        settings.url.get_secret_value(),
        socket_connect_timeout=settings.connect_timeout_s,
        socket_timeout=settings.op_timeout_s,
        retry=Retry(NoBackoff(), 0),
        retry_on_timeout=False,
    )


class RedisCache:
    """Redis-backed cache. While Redis is failing, calls fail fast with :class:`CacheUnavailableError`."""

    def __init__(self, client: Redis, breaker: CircuitBreaker | None = None) -> None:
        self._r = client
        self._breaker = breaker or CircuitBreaker("redis", reset_after_s=5.0)

    async def _call[T](self, op: Callable[[], Awaitable[T]]) -> T:
        if not self._breaker.allow():
            raise CacheUnavailableError("cache circuit open")
        try:
            out = await op()
        except Exception as exc:
            self._breaker.failure()
            raise CacheUnavailableError(type(exc).__name__) from exc
        self._breaker.success()
        return out

    async def get(self, key: str) -> str | None:
        """Value or None."""
        v = await self._call(lambda: self._r.get(key))
        return v.decode("utf-8") if isinstance(v, bytes) else v

    async def set(self, key: str, value: str, ttl_s: int) -> None:
        """Set with expiry."""
        await self._call(lambda: self._r.set(key, value, ex=ttl_s))

    async def set_if_absent(self, key: str, value: str, ttl_s: int) -> bool:
        """SET NX EX."""
        return bool(await self._call(lambda: self._r.set(key, value, ex=ttl_s, nx=True)))

    async def delete(self, key: str) -> None:
        """Remove a key."""
        await self._call(lambda: self._r.delete(key))


def context_key(tenant_id: str, patient_ref: str, hash_key: str) -> str:
    """Cache key for a patient's fetched context (pseudonymised, tenant-scoped)."""
    return f"ctx:v1:{tenant_id}:{pseudonymise(patient_ref, hash_key)}"
