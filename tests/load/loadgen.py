"""Open-model HTTP load generator (asyncio + httpx), the local stand-in for k6.

Same scenario and thresholds as ``check_load.js``: requests are *scheduled* at a constant
arrival rate, independent of response times, and latency is measured from the scheduled
send time. If the generator itself falls behind, that time counts against the service
(no coordinated omission), so results can only be pessimistic.
"""

from __future__ import annotations

import asyncio
import json
import math
import time
import uuid
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import httpx


@dataclass
class Result:
    """Latency samples (seconds) and outcome counters."""

    latencies: list[float] = field(default_factory=list)
    errors: int = 0
    incomplete_claimed_safe: int = 0
    wrong_shape: int = 0
    sent: int = 0
    wall_s: float = 0.0
    lag_max_s: float = 0.0

    def pct(self, p: float) -> float:
        """Nearest-rank percentile in milliseconds."""
        if not self.latencies:
            return math.nan
        xs = sorted(self.latencies)
        k = max(0, min(len(xs) - 1, math.ceil(p / 100 * len(xs)) - 1))
        return xs[k] * 1000

    def summary(self) -> dict[str, Any]:
        """JSON-friendly summary."""
        n = len(self.latencies)
        return {
            "requests": self.sent,
            "ok": n,
            "errors": self.errors,
            "error_rate": self.errors / self.sent if self.sent else 0.0,
            "achieved_rps": round(self.sent / self.wall_s, 1) if self.wall_s else 0.0,
            "p50_ms": round(self.pct(50), 1),
            "p95_ms": round(self.pct(95), 1),
            "p99_ms": round(self.pct(99), 1),
            "max_ms": round(max(self.latencies) * 1000, 1) if n else math.nan,
            "incomplete_claimed_safe": self.incomplete_claimed_safe,
            "wrong_shape": self.wrong_shape,
            "generator_max_lag_ms": round(self.lag_max_s * 1000, 1),
        }


async def run(
    base_url: str,
    tokens: Sequence[str],
    panels: Sequence[list[dict[str, Any]]],
    patients: int,
    *,
    rate: float,
    duration_s: float,
    warmup_s: float = 5.0,
    timeout_s: float = 10.0,
) -> Result:
    """Fire ``rate`` checks per second for ``duration_s`` (after an unmeasured warm-up)."""
    res = Result()
    limits = httpx.Limits(max_connections=2000, max_keepalive_connections=500)
    async with httpx.AsyncClient(base_url=base_url, timeout=timeout_s, limits=limits) as client:

        async def one(i: int, scheduled: float, measure: bool) -> None:
            body = {
                "patient_ref": f"Patient/p{i % patients}",
                "draft_orders": panels[i % len(panels)],
                "options": {},
            }
            headers = {"Authorization": f"Bearer {tokens[i % len(tokens)]}", "Idempotency-Key": uuid.uuid4().hex}
            try:
                r = await client.post("/v1/checks", json=body, headers=headers)
                ok = r.status_code == 200
                data = r.json() if ok else None
            except (httpx.HTTPError, json.JSONDecodeError):
                ok, data = False, None
            if not measure:
                return
            res.sent += 1
            if not ok or data is None:
                res.errors += 1
                return
            res.latencies.append(time.perf_counter() - scheduled)
            if data.get("status") != "complete" and data.get("may_state_no_problems"):
                res.incomplete_claimed_safe += 1
            if len(data.get("checks", ())) != 14:
                res.wrong_shape += 1

        tasks: list[asyncio.Task[None]] = []
        start = time.perf_counter()
        total = int((warmup_s + duration_s) * rate)
        for i in range(total):
            scheduled = start + i / rate
            delay = scheduled - time.perf_counter()
            if delay > 0:
                await asyncio.sleep(delay)
            else:
                res.lag_max_s = max(res.lag_max_s, -delay)
            measure = i >= warmup_s * rate
            tasks.append(asyncio.create_task(one(i, scheduled, measure)))
        await asyncio.gather(*tasks)
        res.wall_s = duration_s
    return res
