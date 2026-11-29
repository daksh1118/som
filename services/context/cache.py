"""Key-value cache abstraction (Redis in deployment, in-memory for tests and local dev).

Keys never contain raw identifiers. Callers pass a pseudonymised patient key (see
:func:`context_key`). Values are JSON strings.
"""

from __future__ import annotations

import time
from typing import Protocol

from redis.asyncio import Redis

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


class RedisCache:
    """Redis-backed cache."""

    def __init__(self, client: Redis) -> None:
        self._r = client

    async def get(self, key: str) -> str | None:
        """Value or None."""
        v = await self._r.get(key)
        return v.decode("utf-8") if isinstance(v, bytes) else v

    async def set(self, key: str, value: str, ttl_s: int) -> None:
        """Set with expiry."""
        await self._r.set(key, value, ex=ttl_s)

    async def set_if_absent(self, key: str, value: str, ttl_s: int) -> bool:
        """SET NX EX."""
        return bool(await self._r.set(key, value, ex=ttl_s, nx=True))

    async def delete(self, key: str) -> None:
        """Remove a key."""
        await self._r.delete(key)


def context_key(tenant_id: str, patient_ref: str, hash_key: str) -> str:
    """Cache key for a patient's fetched context (pseudonymised, tenant-scoped)."""
    return f"ctx:v1:{tenant_id}:{pseudonymise(patient_ref, hash_key)}"
