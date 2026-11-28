from __future__ import annotations

import pytest
from opentelemetry import trace
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode

from services.common.tracing import WorkflowStep, configure_tracing, safe_attributes, step_span

_EXPORTER = InMemorySpanExporter()
_PROVIDER = TracerProvider()
_PROVIDER.add_span_processor(SimpleSpanProcessor(_EXPORTER))


@pytest.fixture(autouse=True)
def _tracer(monkeypatch: pytest.MonkeyPatch) -> None:
    _EXPORTER.clear()
    monkeypatch.setattr(trace, "get_tracer", _PROVIDER.get_tracer)


def test_safe_attributes() -> None:
    out = safe_attributes({"som.patient_id": "P1", "som.note": "free text", "n": 3, "s": "call 9876543210"}, "k")
    assert str(out["som.patient_id"]).startswith("pid:")
    assert "som.note" not in out
    assert out["n"] == 3
    assert out["s"] == "call [PHONE]"


def test_step_span_records_name_and_attributes() -> None:
    with step_span(WorkflowStep.S6_EVALUATE, "k", {"patient_ref": "Patient/1", "meds": 4}):
        pass
    (span,) = _EXPORTER.get_finished_spans()
    assert span.name == "S6.rule_evaluation"
    assert span.attributes is not None
    assert span.attributes["meds"] == 4
    assert "Patient/1" not in str(span.attributes["patient_ref"])


def test_step_span_error_records_type_only() -> None:
    with pytest.raises(ValueError, match="PHI"), step_span(WorkflowStep.S3_CONTEXT, "k"):
        raise ValueError("PHI inside message")
    (span,) = _EXPORTER.get_finished_spans()
    assert span.status.status_code is StatusCode.ERROR
    assert span.status.description == "ValueError"


def test_configure_tracing_without_and_with_endpoint() -> None:
    configure_tracing("svc", None, "0.1.0")
    configure_tracing("svc", "http://localhost:4318/v1/traces", "0.1.0")


def test_all_ten_steps_defined() -> None:
    assert [s.value.split(".")[0] for s in WorkflowStep] == [f"S{i}" for i in range(1, 11)]
