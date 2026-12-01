"""FHIR batch fetch: same context as single requests, one round trip, same degradation semantics."""

from __future__ import annotations

import httpx
import pytest

from services.common.config import FHIRSettings
from services.context.cache import InMemoryCache
from services.context.fhir_client import BatchUnsupportedError, FHIRClient, FHIRNotFoundError, FHIRUnavailableError
from services.context.service import ContextService, FetchedContext
from tests.fhir_fake import AS_OF, FakeFHIR

SINGLE = FHIRSettings(base_url="http://fhir.test/fhir", page_size=2)
BATCH = SINGLE.model_copy(update={"batch": True})


def service(fake: FakeFHIR, settings: FHIRSettings) -> ContextService:
    return ContextService(FHIRClient(settings, fake.transport()), InMemoryCache(), settings, ttl_s=60,
                          hash_key="k", lab_loinc=("2160-0", "29463-7"))


def _shape(ctx: FetchedContext) -> tuple[object, ...]:
    return (
        ctx.patient,
        {k: sorted(r["id"] for r in v) for k, v in ctx.resources.items()},
        sorted(ctx.included),
        ctx.unavailable,
        ctx.warnings,
    )


async def test_batch_gives_the_same_context_with_fewer_round_trips() -> None:
    trips = {"single": 0, "batch": 0}

    def counting(fake: FakeFHIR, mode: str) -> httpx.MockTransport:
        def handle(r: httpx.Request) -> httpx.Response:
            trips[mode] += 1
            return fake.handle(r)

        return httpx.MockTransport(handle)

    results = {}
    for mode, settings in (("single", SINGLE), ("batch", BATCH)):
        fake = FakeFHIR(page_size=50)
        svc = ContextService(FHIRClient(settings, counting(fake, mode)), InMemoryCache(), settings, ttl_s=60,
                             hash_key="k", lab_loinc=("2160-0", "29463-7"))
        results[mode] = await svc.get("t1", "Patient/p1", AS_OF)
    assert _shape(results["batch"]) == _shape(results["single"])
    assert trips == {"single": 7, "batch": 1}  # patient + 6 searches vs one batch


async def test_paging_continues_after_the_batch() -> None:
    single = await service(FakeFHIR(page_size=2), SINGLE).get("t1", "Patient/p1", AS_OF)
    fake = FakeFHIR(page_size=2)
    batched = await service(fake, BATCH).get("t1", "Patient/p1", AS_OF)
    assert _shape(batched) == _shape(single) and fake.batches == 1


async def test_one_failed_search_marks_only_its_source() -> None:
    fake = FakeFHIR(page_size=50)
    fake.fail_with("Observation")
    ctx = await service(fake, BATCH).get("t1", "Patient/p1", AS_OF)
    assert ctx.unavailable == frozenset({"Observation"}) and ctx.patient is not None
    assert "MedicationRequest" in ctx.resources


async def test_patient_not_found_and_patient_failure() -> None:
    with pytest.raises(FHIRNotFoundError):
        await service(FakeFHIR(), BATCH).get("t1", "Patient/nobody", AS_OF)
    fake = FakeFHIR()
    fake.fail_with("Patient")
    ctx = await service(fake, BATCH).get("t1", "Patient/p1", AS_OF)
    assert ctx.patient is None and "Patient" in ctx.unavailable


async def test_whole_batch_failure_degrades_to_history_unavailable() -> None:
    fake = FakeFHIR()
    fake.timeout_on("Condition")  # a transport failure inside the batch fails the whole round trip
    ctx = await service(fake, BATCH).get("t1", "Patient/p1", AS_OF)
    assert ctx.patient is None and not ctx.history_available


async def test_server_without_batch_support_falls_back_once() -> None:
    fake = FakeFHIR(page_size=50)
    fake.batch_status = 405
    svc = service(fake, BATCH)
    first = await svc.get("t1", "Patient/p1", AS_OF)
    assert first.patient is not None and not first.unavailable
    calls = fake.batches
    await svc.invalidate("t1", "Patient/p1")
    await svc.get("t1", "Patient/p1", AS_OF)
    assert fake.batches == calls  # not retried: single requests from then on


async def test_batch_response_validation() -> None:
    def reply(body: dict[str, object], status: int = 200) -> FHIRClient:
        return FHIRClient(BATCH, httpx.MockTransport(lambda _: httpx.Response(status, json=body)))

    with pytest.raises(FHIRUnavailableError, match="does not match"):
        await reply({"resourceType": "Bundle", "type": "batch-response", "entry": []}).batch(["Patient/p1"])
    with pytest.raises(FHIRUnavailableError, match="does not match"):
        await reply({"resourceType": "Bundle", "type": "searchset", "entry": [{}]}).batch(["Patient/p1"])
    with pytest.raises(BatchUnsupportedError):
        await reply({}, 501).batch(["Patient/p1"])
    with pytest.raises(FHIRUnavailableError, match="batch failed"):
        await reply({}, 503).batch(["Patient/p1"])
    ok = await reply({"resourceType": "Bundle", "type": "batch-response",
                      "entry": [{"response": {"status": "weird"}}]}).batch(["Patient/p1"])
    assert ok[0].status == 0 and ok[0].resource is None
