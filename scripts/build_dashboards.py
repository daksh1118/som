"""Generate the Grafana dashboard JSON (``infra/helm/som-polypharmacy/files/dashboards``).

Dashboards are code: edit this file, run it, commit the JSON. ``--check`` fails on drift (CI).

Design: one y-axis per panel, SLO thresholds drawn as dashed lines, status colours reserved for
SLO/safety states, legends always shown, units explicit, no PHI (all labels are closed vocabularies).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

OUT = Path(__file__).resolve().parents[1] / "infra" / "helm" / "som-polypharmacy" / "files" / "dashboards"
DS = {"type": "prometheus", "uid": "${datasource}"}


def _target(expr: str, legend: str, ref: str = "A") -> dict[str, Any]:
    return {"datasource": DS, "expr": expr, "legendFormat": legend, "refId": ref, "range": True}


def _thresholds(*steps: tuple[float | None, str]) -> dict[str, Any]:
    return {"mode": "absolute", "steps": [{"value": v, "color": c} for v, c in steps]}


def timeseries(
    title: str,
    targets: list[dict[str, Any]],
    grid: tuple[int, int, int, int],
    unit: str,
    *,
    description: str = "",
    slo: list[tuple[float, str]] | None = None,
    stack: bool = False,
) -> dict[str, Any]:
    """A line panel; ``slo`` draws dashed threshold lines (value, colour)."""
    x, y, w, h = grid
    steps: list[tuple[float | None, str]] = [(None, "transparent")]
    steps += [(v, c) for v, c in (slo or [])]
    return {
        "type": "timeseries",
        "title": title,
        "description": description,
        "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": targets,
        "fieldConfig": {
            "defaults": {
                "unit": unit,
                "min": 0,
                "custom": {
                    "lineWidth": 2,
                    "fillOpacity": 10 if stack else 0,
                    "showPoints": "never",
                    "stacking": {"mode": "normal" if stack else "none"},
                    "thresholdsStyle": {"mode": "dashed" if slo else "off"},
                },
                "thresholds": _thresholds(*steps),
            },
            "overrides": [],
        },
        "options": {
            "legend": {"displayMode": "table", "placement": "bottom", "calcs": ["lastNotNull", "max"]},
            "tooltip": {"mode": "multi", "sort": "desc"},
        },
    }


def stat(
    title: str, expr: str, grid: tuple[int, int, int, int], unit: str, steps: list[tuple[float | None, str]],
    *, description: str = "", mappings: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """A single-value tile with status thresholds (text carries the meaning, not colour alone)."""
    x, y, w, h = grid
    return {
        "type": "stat",
        "title": title,
        "description": description,
        "datasource": DS,
        "gridPos": {"x": x, "y": y, "w": w, "h": h},
        "targets": [_target(expr, title)],
        "fieldConfig": {
            "defaults": {"unit": unit, "thresholds": _thresholds(*steps), "mappings": mappings or []},
            "overrides": [],
        },
        "options": {"colorMode": "background", "graphMode": "none", "reduceOptions": {"calcs": ["lastNotNull"]}},
    }


def overview() -> dict[str, Any]:
    """Service overview: SLOs, safety state, degradations, explanations, rechecks."""
    q95 = 'histogram_quantile(0.95, sum by (le) (rate(som_check_duration_seconds_bucket{trigger=~"rest|cds"}[5m])))'
    q99 = 'histogram_quantile(0.99, sum by (le) (rate(som_check_duration_seconds_bucket{trigger=~"rest|cds"}[5m])))'
    q50 = 'histogram_quantile(0.50, sum by (le) (rate(som_check_duration_seconds_bucket{trigger=~"rest|cds"}[5m])))'
    loaded_map = [{"type": "value", "options": {
        "0": {"text": "NOT LOADED — checks unavailable", "color": "red"},
        "1": {"text": "Loaded", "color": "green"},
    }}]
    synth_map = [{"type": "value", "options": {
        "0": {"text": "Licensed KB", "color": "green"},
        "1": {"text": "SYNTHETIC — NOT FOR CLINICAL USE", "color": "red"},
    }}]
    panels = [
        stat("Check latency p95", q95, (0, 0, 6, 4), "s", [(None, "green"), (0.3, "orange"), (0.6, "red")],
             description="Target ≤ 300 ms (orange above), p99 target ≤ 600 ms."),
        stat("5xx ratio (5m)", "som:http_error_ratio:rate5m", (6, 0, 6, 4), "percentunit",
             [(None, "green"), (0.001, "orange"), (0.01, "red")], description="Availability target 99.9 %."),
        stat("Knowledge base", "min(som_kb_loaded)", (12, 0, 6, 4), "none", [(None, "red"), (1, "green")],
             mappings=loaded_map),
        stat("KB source", "max(som_kb_synthetic)", (18, 0, 6, 4), "none", [(None, "green"), (1, "red")],
             mappings=synth_map),
        timeseries(
            "Synchronous check latency (S1–S7, S9)",
            [_target(q50, "p50", "A"), _target(q95, "p95", "B"), _target(q99, "p99", "C")],
            (0, 4, 12, 8), "s", slo=[(0.3, "orange"), (0.6, "red")],
            description="Dashed lines: p95 target 300 ms, p99 target 600 ms.",
        ),
        timeseries(
            "Requests by route",
            [_target("sum by (route) (rate(som_http_requests_total[5m]))", "{{route}}")],
            (12, 4, 12, 8), "reqps",
        ),
        timeseries(
            "Workflow step p95",
            [_target(
                "histogram_quantile(0.95, sum by (le, step) (rate(som_workflow_step_duration_seconds_bucket[5m])))",
                "{{step}}",
            )],
            (0, 12, 12, 8), "s", description="Rule evaluation (S6) budget: 20 ms for 30 medicines.",
        ),
        timeseries(
            "Checks not fully performed (by check)",
            [_target('sum by (check) (rate(som_check_results_total{status!="performed"}[15m]))', "{{check}}")],
            (12, 12, 12, 8), "ops",
            description="PARTIAL or NOT_PERFORMED results. Each one is shown to the clinician with its reason.",
        ),
        timeseries(
            "Degradations (dependency × mode)",
            [_target("sum by (dependency, mode) (rate(som_degradations_total[5m]))", "{{dependency}} · {{mode}}")],
            (0, 20, 12, 8), "ops", description="Rows of the graceful-degradation matrix as they happen.",
        ),
        timeseries(
            "Explanations by source",
            [_target("sum by (source, reason) (rate(som_explanations_total[15m]))", "{{source}} · {{reason}}")],
            (12, 20, 12, 8), "ops", stack=True,
            description="llm·accepted = verified model text; template = fallback (LLM down or verifier rejection).",
        ),
        timeseries(
            "Background recheck lag p95",
            [_target("histogram_quantile(0.95, sum by (le) (rate(som_recheck_lag_seconds_bucket[10m])))", "p95")],
            (0, 28, 12, 8), "s", slo=[(10, "red")], description="Target ≤ 10 s after the event.",
        ),
        timeseries(
            "Findings by display tier",
            [_target("sum by (tier) (rate(som_findings_total[15m]))", "{{tier}}")],
            (12, 28, 12, 8), "ops", stack=True,
        ),
    ]
    return {
        "uid": "som-overview",
        "title": "SOM Polypharmacy — service overview",
        "tags": ["som", "clinical-decision-support"],
        "timezone": "browser",
        "schemaVersion": 39,
        "version": 1,
        "refresh": "30s",
        "time": {"from": "now-6h", "to": "now"},
        "templating": {
            "list": [{"name": "datasource", "type": "datasource", "query": "prometheus", "label": "Prometheus"}]
        },
        "annotations": {"list": []},
        "panels": panels,
    }


DASHBOARDS = {"som-overview.json": overview}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true", help="fail if the committed JSON is stale")
    args = parser.parse_args(argv)
    OUT.mkdir(parents=True, exist_ok=True)
    stale = []
    for name, build in DASHBOARDS.items():
        text = json.dumps(build(), indent=2, ensure_ascii=False) + "\n"
        path = OUT / name
        if args.check:
            if not path.exists() or path.read_text(encoding="utf-8") != text:
                stale.append(name)
        else:
            path.write_text(text, encoding="utf-8", newline="\n")
    if stale:
        print("stale dashboards (run scripts/build_dashboards.py):", ", ".join(stale))  # noqa: T201
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
