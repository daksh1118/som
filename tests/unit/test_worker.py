from __future__ import annotations

import asyncio
import datetime as dt

import pytest

from services.event_worker.bus import InMemoryBus
from services.event_worker.events import CheckCompleted, Event, Topic
from services.event_worker.worker import EventWorker, flush_outbox, new_or_worsened
from tests.fhir_fake import AS_OF, FakeFHIR
from tests.unit.test_api import build


def event(i: str = "e1", topic: Topic = Topic.DISPENSED) -> Event:
    return Event(id=i, topic=topic, tenant_id="t1", patient_ref="Patient/p1", occurred_at=AS_OF)


@pytest.fixture
def setup() -> tuple[EventWorker, InMemoryBus, FakeFHIR]:
    fake = FakeFHIR()
    _, state = build(fake)
    bus = InMemoryBus()
    return EventWorker(state, bus), bus, fake


async def test_recheck_publishes_and_dedupes(setup: tuple[EventWorker, InMemoryBus, FakeFHIR]) -> None:
    worker, bus, fake = setup
    first = await worker.handle(event("e1"))
    assert isinstance(first, CheckCompleted)
    assert first.baseline_known is False          # no DB, no cached baseline → everything is new
    assert first.notify and first.new_or_worsened  # e.g. warfarin × on-hold aspirin, renal metformin
    assert bus.published[-1][0] == "check.completed"
    assert "Patient/p1" in fake.calls
    assert await worker.handle(event("e1")) is None  # duplicate delivery


async def test_second_event_with_no_change_does_not_notify(setup: tuple[EventWorker, InMemoryBus, FakeFHIR]) -> None:
    worker, _, _ = setup
    await worker.handle(event("e1"))
    again = await worker.handle(event("e2", Topic.LAB_RESULTED))
    assert again is not None
    assert again.baseline_known is True
    assert again.notify is False and again.new_or_worsened == ()


async def test_new_finding_after_event_notifies(setup: tuple[EventWorker, InMemoryBus, FakeFHIR]) -> None:
    worker, _, fake = setup
    await worker.handle(event("e1"))
    fake.record["MedicationDispense"].append({
        "resourceType": "MedicationDispense", "id": "md-new", "status": "completed",
        "whenHandedOver": (AS_OF - dt.timedelta(days=1)).isoformat(),
        "daysSupply": {"value": 10, "code": "d", "system": "http://unitsofmeasure.org"},
        "medicationCodeableConcept": {"coding": [{"system": "http://snomed.info/sct", "code": "SYN-PRD-0011"}],
                                      "text": "Synclar 500"}})
    out = await worker.handle(event("e2"))
    assert out is not None and out.notify
    assert out.new_or_worsened


async def test_ignored_topics_and_kb_outage(setup: tuple[EventWorker, InMemoryBus, FakeFHIR]) -> None:
    worker, bus, _ = setup
    assert await worker.handle(event("x", Topic.ORDER_DRAFTED)) is None
    worker._s.registry.clear("test")
    assert await worker.handle(event("y")) is None
    assert bus.published == []


async def test_run_loop_skips_malformed(setup: tuple[EventWorker, InMemoryBus, FakeFHIR]) -> None:
    worker, bus, _ = setup
    await bus.queue.put(("med.dispensed", "{not json"))
    await bus.queue.put(("med.dispensed", event("ok").model_dump_json()))
    task = asyncio.create_task(worker.run())
    for _ in range(200):
        if any(t == "check.completed" for t, _, _ in bus.published):
            break
        await asyncio.sleep(0.02)
    task.cancel()
    assert any(t == "check.completed" for t, _, _ in bus.published)


def test_new_or_worsened() -> None:
    base = {"a": "moderate", "b": "major"}
    cur = {"a": "major", "b": "major", "c": "minor"}
    assert new_or_worsened(base, cur) == ["a", "c"]
    assert new_or_worsened(cur, {"a": "moderate"}) == []


async def test_flush_outbox_without_db(setup: tuple[EventWorker, InMemoryBus, FakeFHIR]) -> None:
    worker, _, _ = setup
    from services.context.fhir_client import FHIRClient  # noqa: PLC0415

    assert await flush_outbox(worker._s, FHIRClient(worker._s.settings.fhir), ["t1"]) == {}
