from __future__ import annotations

import asyncio
import uuid
from pathlib import Path

import pytest

from knowledge_base.domain import KBBundle
from knowledge_base.memory import InMemoryKB
from knowledge_base.registry import KBRegistry, ReleaseWatcher
from services.common.errors import ConfigurationError, KBIntegrityError, KBNotLoadedError


def test_empty_registry_raises_not_loaded() -> None:
    reg = KBRegistry(allow_synthetic=True)
    with pytest.raises(KBNotLoadedError) as exc:
        reg.current()
    assert exc.value.status == 503
    assert reg.status().loaded is False


def test_load_directory(fixture_dir: Path) -> None:
    reg = KBRegistry(allow_synthetic=True)
    kb = reg.load_directory(fixture_dir)
    assert reg.current() is kb
    st = reg.status()
    assert st.loaded and st.synthetic and st.release_id is not None and st.release_id.startswith("dir:")


def test_synthetic_refused_when_disallowed(kb: InMemoryKB) -> None:
    reg = KBRegistry(allow_synthetic=False)
    with pytest.raises(ConfigurationError):
        reg.swap(kb)
    assert reg.status().loaded is False


def test_clear_and_record_error(kb: InMemoryKB) -> None:
    reg = KBRegistry(allow_synthetic=True)
    reg.swap(kb)
    reg.record_error("boom")
    assert reg.status().last_error == "boom"
    assert reg.status().loaded
    reg.clear("retired")
    assert reg.status() .last_error == "retired"
    with pytest.raises(KBNotLoadedError):
        reg.current()


class _Source:
    """Fake DB: an active id and a builder, both controllable by the test."""

    def __init__(self, bundle: KBBundle) -> None:
        self.bundle = bundle
        self.active: uuid.UUID | None = None
        self.fetch_error: Exception | None = None
        self.build_error: Exception | None = None
        self.builds = 0

    async def fetch(self) -> uuid.UUID | None:
        if self.fetch_error:
            raise self.fetch_error
        return self.active

    async def build(self, rid: uuid.UUID) -> InMemoryKB:
        self.builds += 1
        if self.build_error:
            raise self.build_error
        return InMemoryKB.from_bundle(self.bundle, release_id=str(rid))


@pytest.fixture
def source(bundle: KBBundle) -> _Source:
    return _Source(bundle)


async def test_watcher_hot_reload_lifecycle(source: _Source) -> None:
    reg = KBRegistry(allow_synthetic=True)
    w = ReleaseWatcher(reg, source.fetch, source.build, poll_seconds=0.01)

    assert await w.refresh_once() is False  # nothing active yet
    r1 = uuid.uuid4()
    source.active = r1
    assert await w.refresh_once() is True
    assert reg.current().info.release_id == str(r1)
    assert await w.refresh_once() is False  # unchanged → no rebuild
    assert source.builds == 1

    r2 = uuid.uuid4()
    source.active = r2
    assert await w.refresh_once() is True
    assert reg.current().info.release_id == str(r2)

    source.active = None  # active release retired → fail visibly, don't keep serving it
    assert await w.refresh_once() is True
    with pytest.raises(KBNotLoadedError):
        reg.current()


async def test_watcher_keeps_previous_release_on_bad_reload(source: _Source) -> None:
    reg = KBRegistry(allow_synthetic=True)
    w = ReleaseWatcher(reg, source.fetch, source.build, poll_seconds=0.01)
    source.active = uuid.uuid4()
    await w.refresh_once()
    good = reg.current()

    source.active = uuid.uuid4()
    source.build_error = KBIntegrityError("checksum mismatch", ["x"])
    assert await w.refresh_once() is False
    assert reg.current() is good
    assert "KBIntegrityError" in (reg.status().last_error or "")

    source.build_error = RuntimeError("db gone")
    assert await w.refresh_once() is False
    assert reg.status().last_error == "reload failed: RuntimeError"


async def test_watcher_survives_fetch_failure(source: _Source) -> None:
    reg = KBRegistry(allow_synthetic=True)
    w = ReleaseWatcher(reg, source.fetch, source.build, poll_seconds=0.01)
    source.fetch_error = OSError("network")
    assert await w.refresh_once() is False
    assert reg.status().last_error == "active-release lookup failed: OSError"


async def test_directory_release_not_cleared_by_empty_db(fixture_dir: Path, source: _Source) -> None:
    reg = KBRegistry(allow_synthetic=True)
    reg.load_directory(fixture_dir)
    w = ReleaseWatcher(reg, source.fetch, source.build, poll_seconds=0.01)
    assert await w.refresh_once() is False
    assert reg.status().loaded


async def test_run_and_stop(source: _Source) -> None:
    reg = KBRegistry(allow_synthetic=True)
    source.active = uuid.uuid4()
    w = ReleaseWatcher(reg, source.fetch, source.build, poll_seconds=0.01)
    task = asyncio.create_task(w.run())
    for _ in range(100):
        if reg.status().loaded:
            break
        await asyncio.sleep(0.01)
    w.stop()
    await asyncio.wait_for(task, timeout=1)
    assert reg.status().loaded
