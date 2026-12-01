"""Event-worker process: ``python -m services.event_worker``.

Consumes recheck topics from Kafka/Redpanda and periodically delivers the FHIR outbox.
Environment: ``SOM_*`` settings plus ``SOM_KAFKA_BOOTSTRAP``, ``SOM_WORKER_TENANTS`` (comma-separated),
``SOM_OUTBOX_INTERVAL_S`` and ``SOM_OPS_PORT`` (health + metrics, default 9100).

The KB is loaded exactly as in the API (:func:`services.agent_api.app.start_kb`), including the
release watcher in database mode, so rechecks always use the active release.
"""

from __future__ import annotations

import asyncio
import os

from services.agent_api.app import build_state, start_kb
from services.common.config import get_settings
from services.common.logs import configure_logging, get_logger
from services.common.ops_server import OpsServer
from services.common.tracing import configure_tracing
from services.context.fhir_client import FHIRClient
from services.event_worker.bus import KafkaBus
from services.event_worker.worker import EventWorker, flush_outbox
from services.rule_engine.version import ENGINE_VERSION

log = get_logger(__name__)


async def _outbox_loop(state: object, fhir: FHIRClient, tenants: list[str], interval: float) -> None:
    while True:
        try:
            await flush_outbox(state, fhir, tenants)  # type: ignore[arg-type]
        except Exception as exc:  # noqa: BLE001
            log.warning("worker.outbox_loop_error", error_type=type(exc).__name__)
        await asyncio.sleep(interval)


async def main() -> None:
    """Run the consumer and the outbox loop until cancelled."""
    settings = get_settings()
    configure_logging(settings.telemetry.log_level, json_output=settings.telemetry.log_json,
                      hash_key=settings.telemetry.patient_id_hash_key.get_secret_value())
    configure_tracing(settings.telemetry.service_name + "-worker", settings.telemetry.otlp_endpoint, ENGINE_VERSION)
    state, closables = await build_state(settings)
    watcher = await start_kb(state, settings)
    ops = OpsServer(ready=lambda: state.registry.status().loaded)
    await ops.start("0.0.0.0", int(os.environ.get("SOM_OPS_PORT", "9100")))  # noqa: S104  # nosec B104 (pod network)
    bus = KafkaBus(os.environ.get("SOM_KAFKA_BOOTSTRAP", "localhost:9092"), group_id="som-event-worker")
    tenants = [t for t in os.environ.get("SOM_WORKER_TENANTS", "").split(",") if t]
    fhir = FHIRClient(settings.fhir)
    try:
        await asyncio.gather(EventWorker(state, bus).run(),
                             _outbox_loop(state, fhir, tenants, float(os.environ.get("SOM_OUTBOX_INTERVAL_S", "10"))))
    finally:
        if watcher is not None:
            watcher.cancel()
        await ops.stop()
        if state.risk is not None:
            await state.risk.drain()
        for close in closables:
            await close()
        await fhir.aclose()


if __name__ == "__main__":  # pragma: no cover
    asyncio.run(main())
