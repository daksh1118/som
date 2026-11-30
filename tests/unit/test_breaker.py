"""Circuit breaker and the fail-fast Redis cache wrapper."""

from __future__ import annotations

import pytest

from services.common.breaker import BreakerState, CircuitBreaker
from services.common.config import RedisSettings
from services.context.cache import CacheUnavailableError, RedisCache, redis_client


class Clock:
    def __init__(self) -> None:
        self.t = 0.0

    def __call__(self) -> float:
        return self.t


def state(b: CircuitBreaker) -> BreakerState:
    """Read the state through a call (mypy would otherwise narrow the property across mutations)."""
    return b.state


def test_breaker_cycle() -> None:
    clock = Clock()
    b = CircuitBreaker("x", failure_threshold=2, reset_after_s=5, clock=clock)
    assert b.allow() and state(b) is BreakerState.CLOSED
    b.failure()
    assert b.allow()  # below threshold
    b.failure()
    assert state(b) is BreakerState.OPEN and not b.allow()
    clock.t = 5
    assert state(b) is BreakerState.HALF_OPEN
    assert b.allow()  # the single trial
    assert not b.allow()  # no second concurrent trial
    b.failure()  # trial failed → open again
    assert state(b) is BreakerState.OPEN
    clock.t = 10
    assert b.allow()
    b.success()
    assert state(b) is BreakerState.CLOSED and b.allow()


def test_breaker_validates() -> None:
    with pytest.raises(ValueError, match="failure_threshold"):
        CircuitBreaker("x", failure_threshold=0)


class FakeRedis:
    def __init__(self) -> None:
        self.data: dict[str, bytes] = {}
        self.down = False
        self.calls = 0

    def _check(self) -> None:
        self.calls += 1
        if self.down:
            raise ConnectionError("down")

    async def get(self, key: str) -> bytes | None:
        self._check()
        return self.data.get(key)

    async def set(self, key: str, value: str, ex: int, nx: bool = False) -> bool:
        self._check()
        if nx and key in self.data:
            return False
        self.data[key] = value.encode()
        return True

    async def delete(self, key: str) -> None:
        self._check()
        self.data.pop(key, None)


async def test_redis_cache_fails_fast_while_open() -> None:
    fake, clock = FakeRedis(), Clock()
    cache = RedisCache(fake, CircuitBreaker("redis", reset_after_s=5, clock=clock))  # type: ignore[arg-type]
    await cache.set("k", "v", 10)
    assert await cache.get("k") == "v"
    assert await cache.set_if_absent("k", "w", 10) is False
    fake.down = True
    with pytest.raises(CacheUnavailableError):
        await cache.get("k")
    calls = fake.calls
    with pytest.raises(CacheUnavailableError, match="circuit open"):
        await cache.delete("k")
    assert fake.calls == calls  # no network call while open
    fake.down, clock.t = False, 5
    await cache.delete("k")  # half-open trial succeeds → closed
    assert await cache.get("k") is None


def test_redis_client_is_bounded() -> None:
    r = redis_client(RedisSettings(connect_timeout_s=0.1, op_timeout_s=0.15))
    kw = r.connection_pool.connection_kwargs
    assert kw["socket_connect_timeout"] == 0.1 and kw["socket_timeout"] == 0.15


def test_db_breaker_skips_db_after_failure() -> None:
    from services.agent_api.app import get_principal  # noqa: PLC0415
    from tests.fhir_fake import FakeFHIR  # noqa: PLC0415
    from tests.unit.test_api import DOCTOR, body, build, draft  # noqa: PLC0415

    calls = {"n": 0}

    def sessions() -> object:
        calls["n"] += 1
        raise ConnectionRefusedError

    client, state = build(FakeFHIR())
    state.sessions = sessions  # type: ignore[assignment]
    client.app.dependency_overrides[get_principal] = lambda: DOCTOR  # type: ignore[attr-defined]
    req = body(draft("d1", "Synfarin 5"))
    with client:
        r1 = client.post("/v1/checks", json=req, headers={"Idempotency-Key": "b1"}).json()
        first = calls["n"]
        r2 = client.post("/v1/checks", json=req, headers={"Idempotency-Key": "b2"}).json()
    assert first == 1  # S1 failed and opened the breaker; S7 and S9 skipped the DB
    assert calls["n"] == first  # second check never touched the DB
    assert r1["persisted"] is False and r2["persisted"] is False
    assert state.breaker.state.value == "open"


def test_engine_options_for_pgbouncer(monkeypatch: pytest.MonkeyPatch) -> None:
    from services.common import db  # noqa: PLC0415
    from services.common.config import DatabaseSettings  # noqa: PLC0415

    seen: list[dict[str, object]] = []
    monkeypatch.setattr(db, "create_async_engine", lambda url, **kw: seen.append(kw))
    db.create_engine(DatabaseSettings())
    db.create_engine(DatabaseSettings(pgbouncer=True, connect_timeout_s=0.5))
    plain, pooled = (kw["connect_args"] for kw in seen)
    assert seen[0]["pool_timeout"] == 1.0
    assert "statement_cache_size" not in plain  # type: ignore[operator]
    assert pooled["statement_cache_size"] == 0 and pooled["timeout"] == 0.5  # type: ignore[index]
