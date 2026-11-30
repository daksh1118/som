"""Production server: ``python -m services.agent_api.serve``.

Runs uvicorn with several worker processes per pod. The synchronous check is CPU-bound in
S6 (rule evaluation), so one event loop per CPU is needed to reach the per-pod throughput
target. Environment:

* ``SOM_SERVER_WORKERS``: worker processes (default 2; set to the pod's CPU limit).
* ``SOM_SERVER_PORT``: listen port (default 8000).
* ``SOM_FORWARDED_ALLOW_IPS``: proxies trusted for ``X-Forwarded-*`` (default: none).
* ``PROMETHEUS_MULTIPROC_DIR``: required when workers > 1. Emptied at start so stale samples
  from a previous container run are not exported.

Access logs are off: request paths can contain identifiers (e.g. a patient id in the
timeline route). Request metrics are recorded per route *template* instead.
"""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import uvicorn


def _prepare_multiproc_dir(workers: int) -> None:
    directory = os.environ.get("PROMETHEUS_MULTIPROC_DIR")
    if not directory:
        if workers > 1:
            raise SystemExit("PROMETHEUS_MULTIPROC_DIR must be set when SOM_SERVER_WORKERS > 1")
        return
    path = Path(directory)
    if path.exists():
        for child in path.iterdir():
            if child.is_dir():
                shutil.rmtree(child)
            else:
                child.unlink()
    path.mkdir(parents=True, exist_ok=True)


def main() -> None:  # pragma: no cover (process entrypoint; exercised by the container smoke test)
    """Start uvicorn."""
    workers = int(os.environ.get("SOM_SERVER_WORKERS", "2"))
    _prepare_multiproc_dir(workers)
    uvicorn.run(
        "services.agent_api.app:create_app",
        factory=True,
        host="0.0.0.0",  # noqa: S104  # nosec B104 (container network; reached only via Service/NetworkPolicy)
        port=int(os.environ.get("SOM_SERVER_PORT", "8000")),
        workers=workers,
        proxy_headers=True,
        forwarded_allow_ips=os.environ.get("SOM_FORWARDED_ALLOW_IPS", ""),
        server_header=False,
        access_log=False,
        log_config=None,
        timeout_graceful_shutdown=20,
        timeout_keep_alive=15,
    )


if __name__ == "__main__":  # pragma: no cover
    main()
