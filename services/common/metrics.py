"""Prometheus metrics (no PHI: labels are closed vocabularies only).

Label values are fixed enums (check codes, statuses, workflow steps, dependency names, route
*templates*). Identifiers, free text and patient data never become label values. Every
label set is bounded, so metric cardinality is fixed.

Multi-process servers (several uvicorn workers per pod) set ``PROMETHEUS_MULTIPROC_DIR``;
:func:`render` then aggregates all workers' samples.
"""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from typing import Final

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
    multiprocess,
)
from starlette.routing import Match
from starlette.types import ASGIApp, Message, Receive, Scope, Send

#: Synchronous check SLO: p95 ≤ 300 ms, p99 ≤ 600 ms (specification §PERFORMANCE). Buckets
#: bracket both thresholds so histogram_quantile() is accurate where it matters.
LATENCY_BUCKETS: Final = (0.01, 0.025, 0.05, 0.1, 0.15, 0.2, 0.25, 0.3, 0.4, 0.5, 0.6, 0.8, 1.0, 2.0, 5.0)
STEP_BUCKETS: Final = (0.001, 0.0025, 0.005, 0.01, 0.02, 0.05, 0.1, 0.2, 0.5, 1.0, 2.0)
#: Background recheck SLO: ≤ 10 s after the event.
RECHECK_BUCKETS: Final = (0.5, 1, 2, 3, 5, 7.5, 10, 15, 30, 60)
EXPLAIN_BUCKETS: Final = (0.1, 0.25, 0.5, 1, 1.5, 2, 3, 4, 6, 10)

CHECK_DURATION = Histogram(
    "som_check_duration_seconds",
    "End-to-end synchronous check (S1–S7, S9), excluding LLM explanations.",
    ["trigger", "status"],
    buckets=LATENCY_BUCKETS,
)
STEP_DURATION = Histogram(
    "som_workflow_step_duration_seconds",
    "Duration of one workflow step (S1–S10).",
    ["step"],
    buckets=STEP_BUCKETS,
)
CHECK_RESULTS = Counter(
    "som_check_results_total",
    "Per-check outcomes (C01–C14 × performed/partial/not_performed).",
    ["check", "status"],
)
FINDINGS = Counter("som_findings_total", "Findings by check and display tier.", ["check", "tier"])
DEGRADATIONS = Counter(
    "som_degradations_total",
    "A dependency was unavailable and the service degraded (matrix row).",
    ["dependency", "mode"],
)
EXPLANATIONS = Counter(
    "som_explanations_total",
    "Explanations served, by source (llm verified / template fallback) and fallback reason.",
    ["source", "reason"],
)
EXPLANATION_DURATION = Histogram(
    "som_explanation_duration_seconds", "Time to produce one explanation.", ["source"], buckets=EXPLAIN_BUCKETS
)
ACTIONS = Counter("som_clinician_actions_total", "Clinician actions on findings.", ["action"])
RECHECK_LAG = Histogram(
    "som_recheck_lag_seconds",
    "Background recheck latency: event time → recheck result stored.",
    ["event"],
    buckets=RECHECK_BUCKETS,
)
EVENTS = Counter("som_events_total", "Events consumed by the worker, by type and outcome.", ["event", "outcome"])
KB_LOADED = Gauge(
    "som_kb_loaded",
    "1 if an active KB release is loaded in this process.",
    multiprocess_mode="min",
)
KB_SYNTHETIC = Gauge("som_kb_synthetic", "1 if the loaded KB is the synthetic fixture.", multiprocess_mode="max")
HTTP_REQUESTS = Counter(
    "som_http_requests_total", "HTTP requests by route template and status class.", ["method", "route", "status"]
)
HTTP_DURATION = Histogram(
    "som_http_request_duration_seconds",
    "HTTP request duration by route template.",
    ["method", "route"],
    buckets=LATENCY_BUCKETS,
)

DEPENDENCIES: Final = frozenset({"fhir", "terminology", "llm", "asr", "db", "cache", "access", "kb"})
RISK_SHADOW = Counter(
    "som_risk_shadow_total",
    "Shadow risk-model scores by outcome (saved / failed / not_saved) and band (low / medium / high / none).",
    ["outcome", "band"],
)
RISK_MODEL_LOADED = Gauge(
    "som_risk_model_loaded", "1 if a shadow risk model is loaded in this process.", multiprocess_mode="min"
)
SMART_TOKENS = Counter(
    "som_smart_token_total",
    "SMART backend-services sign-ins by outcome (issued / failed / stale_reused: renewal failed, "
    "the current token was still valid and was used).",
    ["outcome"],
)
DICTATIONS = Counter(
    "som_dictations_total",
    "Dictation uploads by outcome (transcribed / disabled / unavailable / rejected).",
    ["outcome"],
)


def degraded(dependency: str, mode: str) -> None:
    """Count one degradation. ``dependency`` must be one of :data:`DEPENDENCIES`."""
    if dependency not in DEPENDENCIES:
        raise ValueError(f"unknown dependency label {dependency!r}")
    DEGRADATIONS.labels(dependency=dependency, mode=mode).inc()


def render() -> tuple[bytes, str]:
    """Exposition text for ``/metrics`` (aggregated across workers in multi-process mode)."""
    if os.environ.get("PROMETHEUS_MULTIPROC_DIR"):
        registry = CollectorRegistry()
        multiprocess.MultiProcessCollector(registry)  # type: ignore[no-untyped-call]
        return generate_latest(registry), CONTENT_TYPE_LATEST
    return generate_latest(), CONTENT_TYPE_LATEST


def _route_template(app: ASGIApp, scope: Scope) -> str:
    """The matched route's path *template* (e.g. ``/v1/checks/{check_id}``), never the raw path."""
    router = getattr(app, "router", None)
    for route in getattr(router, "routes", ()):
        match, _ = route.matches(scope)
        if match is Match.FULL:
            return str(getattr(route, "path", "unmatched"))
    return "unmatched"


class MetricsMiddleware:
    """Pure-ASGI middleware recording request counts and durations per route template."""

    def __init__(self, app: ASGIApp, root: Callable[[], ASGIApp]) -> None:
        self.app = app
        self._root = root

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope.get("path") == "/metrics":
            await self.app(scope, receive, send)
            return
        route = _route_template(self._root(), scope)
        method = scope.get("method", "GET")
        status = {"code": 500}
        t0 = time.perf_counter()

        async def send_wrapper(message: Message) -> None:
            if message["type"] == "http.response.start":
                status["code"] = int(message["status"])
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        finally:
            HTTP_DURATION.labels(method=method, route=route).observe(time.perf_counter() - t0)
            HTTP_REQUESTS.labels(method=method, route=route, status=f"{status['code'] // 100}xx").inc()
