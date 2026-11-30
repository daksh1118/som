"""Minimal operations HTTP endpoint for non-HTTP processes (the event worker).

Serves ``GET /health/live``, ``GET /health/ready`` and ``GET /metrics`` on a cluster-internal
port for Kubernetes probes and Prometheus. Nothing else: any other path is 404, and any other
method is 405. No request data is logged.
"""

from __future__ import annotations

import asyncio
import contextlib
from collections.abc import Callable

from services.common import metrics

_MAX_REQUEST_LINE = 1024


def _response(status: str, body: bytes, ctype: str = "text/plain; charset=utf-8") -> bytes:
    head = f"HTTP/1.1 {status}\r\nContent-Type: {ctype}\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    return head.encode("ascii") + body


class OpsServer:
    """Liveness, readiness (``ready()``) and metrics over a tiny asyncio HTTP/1.1 server."""

    def __init__(self, ready: Callable[[], bool]) -> None:
        self._ready = ready
        self._server: asyncio.base_events.Server | None = None

    @property
    def port(self) -> int:
        """Bound port (useful when started on port 0)."""
        if self._server is None:
            raise RuntimeError("not started")
        return int(self._server.sockets[0].getsockname()[1])

    async def start(self, host: str, port: int) -> None:
        """Bind and serve in the background."""
        self._server = await asyncio.start_server(self._handle, host, port)

    async def stop(self) -> None:
        """Stop serving."""
        if self._server is not None:
            self._server.close()
            await self._server.wait_closed()
            self._server = None

    def route(self, method: str, path: str) -> bytes:
        """Response bytes for one request line (pure; unit-tested)."""
        if method != "GET":
            return _response("405 Method Not Allowed", b"method not allowed\n")
        if path == "/health/live":
            return _response("200 OK", b'{"status":"live"}', "application/json")
        if path == "/health/ready":
            ok = False
            with contextlib.suppress(Exception):
                ok = bool(self._ready())
            body = b'{"ready":true}' if ok else b'{"ready":false}'
            return _response("200 OK" if ok else "503 Service Unavailable", body, "application/json")
        if path == "/metrics":
            data, ctype = metrics.render()
            return _response("200 OK", data, ctype)
        return _response("404 Not Found", b"not found\n")

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            line = await asyncio.wait_for(reader.readline(), timeout=5)
            parts = line[:_MAX_REQUEST_LINE].decode("ascii", "replace").split()
            method, path = (parts[0], parts[1].split("?", 1)[0]) if len(parts) >= 2 else ("", "")
            writer.write(self.route(method, path))
            await writer.drain()
        except (TimeoutError, ConnectionError):
            pass
        finally:
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()
