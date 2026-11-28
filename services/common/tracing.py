"""OpenTelemetry tracing helpers.

Every workflow step S1–S10 runs inside :func:`step_span`. Span attributes are passed
through :func:`safe_attributes`, which pseudonymises identifiers and refuses free text,
so traces never carry PHI.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from enum import StrEnum

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor
from opentelemetry.trace import Span, Status, StatusCode
from opentelemetry.util.types import AttributeValue

from services.common.hashing import pseudonymise
from services.common.logs import IDENTIFIER_KEYS, REDACTED_KEYS, scrub_text

_TRACER_NAME = "som.polypharmacy"


class WorkflowStep(StrEnum):
    """Workflow state-machine steps (see specification §END-TO-END WORKFLOW)."""

    S1_TRIGGER = "S1.trigger"
    S2_PARSE = "S2.input_parsing"
    S3_CONTEXT = "S3.context_fetch"
    S4_NORMALISE = "S4.normalisation"
    S5_RECONCILE = "S5.reconciliation"
    S6_EVALUATE = "S6.rule_evaluation"
    S7_PRIORITISE = "S7.prioritisation"
    S8_EXPLAIN = "S8.explanation"
    S9_RESPOND = "S9.response"
    S10_ACTION = "S10.clinician_action"


def configure_tracing(service_name: str, otlp_endpoint: str | None, version: str) -> None:
    """Install a global TracerProvider. Without an endpoint, spans are created but not exported."""
    provider = TracerProvider(
        resource=Resource.create({"service.name": service_name, "service.version": version})
    )
    if otlp_endpoint:
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (  # noqa: PLC0415
            OTLPSpanExporter,
        )

        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=otlp_endpoint)))
    trace.set_tracer_provider(provider)


def safe_attributes(
    attributes: Mapping[str, AttributeValue], hash_key: str
) -> dict[str, AttributeValue]:
    """Return span attributes with identifiers pseudonymised and PHI keys dropped."""
    out: dict[str, AttributeValue] = {}
    for key, value in attributes.items():
        leaf = key.rsplit(".", 1)[-1].lower()
        if leaf in REDACTED_KEYS:
            continue
        if leaf in IDENTIFIER_KEYS:
            out[key] = "pid:" + pseudonymise(str(value), hash_key)
        elif isinstance(value, str):
            out[key] = scrub_text(value)
        else:
            out[key] = value
    return out


@contextmanager
def step_span(
    step: WorkflowStep,
    hash_key: str,
    attributes: Mapping[str, AttributeValue] | None = None,
) -> Iterator[Span]:
    """Open a span for a workflow step; record failure status on exception."""
    tracer = trace.get_tracer(_TRACER_NAME)
    # OTel's defaults record the exception *message* and stack on the span. Messages may
    # embed patient data, so both are disabled and only the exception type is recorded.
    with tracer.start_as_current_span(
        step.value,
        attributes=safe_attributes(attributes or {}, hash_key),
        record_exception=False,
        set_status_on_exception=False,
    ) as span:
        try:
            yield span
        except Exception as exc:
            # Record the exception *type* only: messages may embed data.
            span.set_status(Status(StatusCode.ERROR, type(exc).__name__))
            raise
