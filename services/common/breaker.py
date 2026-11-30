"""Circuit breaker for optional dependencies on the synchronous check path.

When a dependency the check can do without (the database for idempotency lookups,
override suppression and persistence) fails, every further attempt would cost a full
connect timeout. The breaker opens after ``failure_threshold`` consecutive failures and
short-circuits calls for ``reset_after_s``, then lets exactly one trial call through
(half-open): success closes it, failure re-opens it.

The breaker only decides whether to *try*. Callers keep their visible degradation
(e.g. "This result could not be recorded"), so skipping never looks like success.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from enum import StrEnum


class BreakerState(StrEnum):
    """Breaker state."""

    CLOSED = "closed"
    OPEN = "open"
    HALF_OPEN = "half_open"


class CircuitBreaker:
    """Consecutive-failure breaker with a single half-open trial. Not thread-safe (one event loop)."""

    def __init__(
        self,
        name: str,
        *,
        failure_threshold: int = 1,
        reset_after_s: float = 5.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if failure_threshold < 1 or reset_after_s <= 0:
            raise ValueError("failure_threshold must be >= 1 and reset_after_s > 0")
        self.name = name
        self._threshold = failure_threshold
        self._reset = reset_after_s
        self._clock = clock
        self._failures = 0
        self._opened_at: float | None = None
        self._trial_in_flight = False

    @property
    def state(self) -> BreakerState:
        """Current state."""
        if self._opened_at is None:
            return BreakerState.CLOSED
        if self._clock() - self._opened_at >= self._reset:
            return BreakerState.HALF_OPEN
        return BreakerState.OPEN

    def allow(self) -> bool:
        """True if a call may be attempted now (claims the half-open trial)."""
        state = self.state
        if state is BreakerState.CLOSED:
            return True
        if state is BreakerState.HALF_OPEN and not self._trial_in_flight:
            self._trial_in_flight = True
            return True
        return False

    def success(self) -> None:
        """Record a successful call: close the breaker."""
        self._failures = 0
        self._opened_at = None
        self._trial_in_flight = False

    def failure(self) -> None:
        """Record a failed call: open the breaker once the threshold is reached (or the trial failed)."""
        self._failures += 1
        if self._trial_in_flight or self._failures >= self._threshold:
            self._opened_at = self._clock()
        self._trial_in_flight = False
