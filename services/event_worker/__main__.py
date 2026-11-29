"""Event-worker process: ``python -m services.event_worker``.

Consumes recheck topics from Kafka/Redpanda and periodically delivers the FHIR outbox.
Environment: ``SOM_*`` settings plus ``SOM_KAFKA_BOOTSTRAP``, ``SOM_WORKER_TENANTS`` (comma-separated)
and ``SOM_OUTBOX_INTERVAL_S``.
"""

from __future__ import annotations

import asyncio
import os

from services.agent_api.app import build_state
from services.common.config import get_settings
from services.common.logs import configure_logging, get_logger
from services.context.fhir_client import FHIRClient
from services.event_worker.bus import KafkaBus
from services.event_worker.worker import EventWorker, flush_outbox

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
    state, closables = await build_state(settings)
    if settings.kb.source == "directory":
        state.registry.load_directory(settings.kb.bundle_dir)
    bus = KafkaBus(os.environ.get("SOM_KAFKA_BOOTSTRAP", "localhost:9092"), group_id="som-event-worker")
    tenants = [t for t in os.environ.get("SOM_WORKER_TENANTS", "").split(",") if t]
    fhir = FHIRClient(settings.fhir)
    try:
        await asyncio.gather(EventWorker(state, bus).run(),
                             _outbox_loop(state, fhir, tenants, float(os.environ.get("SOM_OUTBOX_INTERVAL_S", "10"))))
    finally:
        for close in closables:
            await close()
        await fhir.aclose()


if __name__ == "__main__":  # pragma: no cover
    asyncio.run(main())
