"""Operations plumbing: worker ops server, server entrypoint helpers, shared KB start-up."""

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from knowledge_base.registry import KBRegistry
from services.agent_api import serve
from services.agent_api.app import start_kb
from services.common.config import KBSettings, Settings
from services.common.ops_server import OpsServer
from tests.conftest import FIXTURE_DIR
from tests.fhir_fake import FakeFHIR
from tests.unit.test_api import build


async def _get(port: int, raw: bytes) -> bytes:
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(raw)
    await writer.drain()
    data = await reader.read()
    writer.close()
    return data


async def test_ops_server_probes_and_metrics() -> None:
    state = {"ready": False}
    ops = OpsServer(ready=lambda: state["ready"])
    await ops.start("127.0.0.1", 0)
    try:
        assert b"200 OK" in await _get(ops.port, b"GET /health/live HTTP/1.1\r\n\r\n")
        assert b"503" in await _get(ops.port, b"GET /health/ready HTTP/1.1\r\n\r\n")
        state["ready"] = True
        assert b'{"ready":true}' in await _get(ops.port, b"GET /health/ready?x=1 HTTP/1.1\r\n\r\n")
        assert b"som_" in await _get(ops.port, b"GET /metrics HTTP/1.1\r\n\r\n")
        assert b"404" in await _get(ops.port, b"GET /v1/checks HTTP/1.1\r\n\r\n")
        assert b"405" in await _get(ops.port, b"POST /metrics HTTP/1.1\r\n\r\n")
        assert b"405" in await _get(ops.port, b"\r\n")
    finally:
        await ops.stop()
    with pytest.raises(RuntimeError):
        _ = ops.port


def test_ready_callback_failure_is_not_ready() -> None:
    def boom() -> bool:
        raise RuntimeError

    assert b"503" in OpsServer(ready=boom).route("GET", "/health/ready")


def test_multiproc_dir_is_emptied(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    d = tmp_path / "prom"
    (d / "sub").mkdir(parents=True)
    (d / "counter_1.db").write_bytes(b"stale")
    monkeypatch.setenv("PROMETHEUS_MULTIPROC_DIR", str(d))
    serve._prepare_multiproc_dir(4)
    assert d.exists() and list(d.iterdir()) == []


def test_multiproc_dir_required_for_several_workers(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("PROMETHEUS_MULTIPROC_DIR", raising=False)
    serve._prepare_multiproc_dir(1)
    with pytest.raises(SystemExit, match="PROMETHEUS_MULTIPROC_DIR"):
        serve._prepare_multiproc_dir(2)


async def test_start_kb_directory_and_no_db() -> None:
    _, state = build(FakeFHIR(), kb_loaded=False)
    settings = Settings(kb=KBSettings(source="directory", bundle_dir=FIXTURE_DIR, allow_synthetic=True))
    assert await start_kb(state, settings) is None
    assert state.registry.status().loaded
    state.registry = KBRegistry(allow_synthetic=True)
    assert await start_kb(state, Settings(kb=KBSettings(source="database"))) is None  # no sessions → nothing
    assert not state.registry.status().loaded
