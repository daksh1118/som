"""End-to-end stack for the Playwright tests: SMART/FHIR fake + the real agent API process.

    uv run python -m tests.e2e.stack            (Playwright's webServer starts this)

* SMART authorization server + FHIR (synthetic Patient/p1) on ``SOM_E2E_SMART_PORT`` (18090).
* Agent API on ``SOM_E2E_API_PORT`` (18000): synthetic KB, tokens verified against the fake's JWKS.
* ``SOM_E2E_DATABASE_URL`` (optional): a PostgreSQL admin URL. The schema is migrated and the API
  connects as a non-superuser app role, so results are persisted and clinician actions work.
  Without it, the API runs with the database down (results shown with "could not be recorded").

The web app (Vite dev server, started by Playwright) proxies ``/v1`` to the API, so the browser
sees one origin, as in deployment. Runs until terminated; children are killed with it.
"""

from __future__ import annotations

import os
import signal
import sys
import tempfile
import time
from pathlib import Path
from types import FrameType

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa

from tests.chaos.test_killed_services import free_port, kill_tree, popen, wait_port

REPO = Path(__file__).resolve().parents[2]


def main() -> int:  # pragma: no cover (process orchestration; exercised by the Playwright run)
    smart_port = int(os.environ.get("SOM_E2E_SMART_PORT", "18090"))
    api_port = int(os.environ.get("SOM_E2E_API_PORT", "18000"))
    work = Path(tempfile.mkdtemp(prefix="som-e2e-"))
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    (work / "key.pem").write_bytes(
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
    )
    base = f"http://127.0.0.1:{smart_port}"
    db_url = f"postgresql+asyncpg://x@127.0.0.1:{free_port()}/x"
    if os.environ.get("SOM_E2E_DATABASE_URL"):
        from tests.load.run_local import _prepare_db  # noqa: PLC0415

        db_url = _prepare_db(os.environ["SOM_E2E_DATABASE_URL"])
    env = {k: v for k, v in os.environ.items() if not k.startswith("SOM_")}
    env.update({
        "SOM_ENVIRONMENT": "local", "SOM_KB__SOURCE": "directory", "SOM_KB__ALLOW_SYNTHETIC": "true",
        "SOM_FHIR__BASE_URL": f"{base}/fhir",
        "SOM_AUTH__ISSUER": f"{base}/auth", "SOM_AUTH__JWKS_URL": f"{base}/jwks",
        "SOM_AUTH__AUDIENCE": "som-polypharmacy",
        "SOM_REDIS__URL": f"redis://127.0.0.1:{free_port()}/0",  # no Redis: cache bypassed
        "SOM_DATABASE__URL": db_url,
        "SOM_SERVER_PORT": str(api_port), "SOM_SERVER_WORKERS": "1",
        "SOM_TELEMETRY__LOG_LEVEL": "WARNING", "PYTHONPATH": str(REPO),
    })
    procs = [popen([sys.executable, "-m", "tests.chaos.fakes", "smart", str(smart_port), "--key", str(work / "key.pem")])]
    stopping = False

    def stop(_sig: int, _frame: FrameType | None) -> None:
        nonlocal stopping
        stopping = True

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    try:
        wait_port(smart_port)
        procs.append(popen([sys.executable, "-m", "services.agent_api.serve"], env))
        wait_port(api_port, timeout=90)
        print(f"e2e stack ready: smart={base} api=http://127.0.0.1:{api_port}", flush=True)  # noqa: T201
        while not stopping and all(p.poll() is None for p in procs):
            time.sleep(0.5)
    finally:
        for p in procs:
            kill_tree(p)
    return 0


if __name__ == "__main__":  # pragma: no cover
    sys.exit(main())
