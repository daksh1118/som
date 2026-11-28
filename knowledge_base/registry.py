"""Process-wide holder of the active in-memory KB, with hot reload.

* :class:`KBRegistry` holds one immutable :class:`InMemoryKB` and swaps it atomically.
  Readers grab a reference once per check, so a check runs against a single release even
  if a swap happens mid-request.
* :class:`ReleaseWatcher` polls the database for the active release id and reloads when
  it changes (hot reload on activation). If a reload fails, the previous release stays
  loaded and the failure is reported. If no release is active, the registry is cleared:
  running checks against a retired KB would be silently wrong.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path

from knowledge_base.loader import load_bundle_from_directory
from knowledge_base.memory import InMemoryKB
from services.common.errors import ConfigurationError, KBIntegrityError, KBNotLoadedError
from services.common.logs import get_logger

log = get_logger(__name__)


@dataclass(frozen=True, slots=True)
class RegistryStatus:
    """Snapshot for /health/ready."""

    loaded: bool
    release_id: str | None
    version: str | None
    synthetic: bool | None
    last_error: str | None


class KBRegistry:
    """Thread-safe holder of the current :class:`InMemoryKB`."""

    def __init__(self, *, allow_synthetic: bool) -> None:
        self._allow_synthetic = allow_synthetic
        self._kb: InMemoryKB | None = None
        self._last_error: str | None = None
        self._lock = threading.Lock()

    def current(self) -> InMemoryKB:
        """Return the loaded KB.

        Raises:
            KBNotLoadedError: if nothing is loaded. Callers must surface this as
                "Medication safety check unavailable", never as "no problems found".
        """
        kb = self._kb
        if kb is None:
            raise KBNotLoadedError()
        return kb

    def swap(self, kb: InMemoryKB) -> None:
        """Atomically install ``kb``."""
        if kb.info.synthetic and not self._allow_synthetic:
            raise ConfigurationError("Refusing to load a synthetic KB release in this environment.")
        with self._lock:
            previous = self._kb
            self._kb = kb
            self._last_error = None
        log.info(
            "kb.swapped",
            release_id=kb.info.release_id,
            version=kb.info.version,
            previous=previous.info.version if previous else None,
            synthetic=kb.info.synthetic,
        )

    def clear(self, reason: str) -> None:
        """Unload the KB (e.g. the active release was retired)."""
        with self._lock:
            self._kb = None
            self._last_error = reason
        log.warning("kb.cleared", reason=reason)

    def record_error(self, error: str) -> None:
        """Remember a reload failure (the existing KB, if any, stays loaded)."""
        with self._lock:
            self._last_error = error

    def status(self) -> RegistryStatus:
        """Readiness snapshot."""
        kb = self._kb
        return RegistryStatus(
            loaded=kb is not None,
            release_id=kb.info.release_id if kb else None,
            version=kb.info.version if kb else None,
            synthetic=kb.info.synthetic if kb else None,
            last_error=self._last_error,
        )

    def load_directory(self, path: Path) -> InMemoryKB:
        """Load a bundle from disk (development/test mode) and install it."""
        bundle = load_bundle_from_directory(path)
        kb = InMemoryKB.from_bundle(bundle, release_id=f"dir:{bundle.checksum[:12]}")
        self.swap(kb)
        return kb


#: Returns the id of the currently active release (or None).
ActiveIdFetcher = Callable[[], Awaitable[uuid.UUID | None]]
#: Builds the in-memory KB for a release id (loads + verifies from DB).
KBBuilder = Callable[[uuid.UUID], Awaitable[InMemoryKB]]


class ReleaseWatcher:
    """Polls for activation changes and hot-reloads the registry."""

    def __init__(
        self,
        registry: KBRegistry,
        fetch_active_id: ActiveIdFetcher,
        build: KBBuilder,
        poll_seconds: float,
    ) -> None:
        self._registry = registry
        self._fetch = fetch_active_id
        self._build = build
        self._poll = poll_seconds
        self._stop = asyncio.Event()

    async def refresh_once(self) -> bool:
        """Do one poll. Return True if the registry changed.

        Errors fetching or building are recorded, never raised. The registry keeps its
        current release, and readiness reports ``last_error``.
        """
        try:
            active = await self._fetch()
        except Exception as exc:  # noqa: BLE001 (any DB failure must not crash the watcher)
            self._registry.record_error(f"active-release lookup failed: {type(exc).__name__}")
            log.warning("kb.poll_failed", error_type=type(exc).__name__)
            return False

        current = self._registry.status().release_id
        if active is None:
            if current is not None and not current.startswith("dir:"):
                self._registry.clear("no active KB release")
                return True
            return False
        if str(active) == current:
            return False
        try:
            kb = await self._build(active)
            self._registry.swap(kb)
        except (KBIntegrityError, ConfigurationError) as exc:
            self._registry.record_error(f"{type(exc).__name__}: {exc.detail}")
            log.error("kb.reload_rejected", release_id=str(active), error_type=type(exc).__name__)
            return False
        except Exception as exc:  # noqa: BLE001
            self._registry.record_error(f"reload failed: {type(exc).__name__}")
            log.error("kb.reload_failed", release_id=str(active), error_type=type(exc).__name__)
            return False
        return True

    async def run(self) -> None:
        """Poll until :meth:`stop` is called."""
        while not self._stop.is_set():
            await self.refresh_once()
            try:
                await asyncio.wait_for(self._stop.wait(), timeout=self._poll)
            except TimeoutError:
                continue

    def stop(self) -> None:
        """Ask :meth:`run` to exit after the current poll."""
        self._stop.set()
