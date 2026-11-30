"""Generate the SMART app's test fixtures from the real backend (synthetic KB + fake FHIR patient).

The web tests then exercise the UI against responses with exactly the production shape.
Usage: ``uv run python scripts/export_ui_fixtures.py [--check]`` (``--check``: fail if stale; CI).
"""

from __future__ import annotations

import asyncio
import json
import sys
from decimal import Decimal
from pathlib import Path
from typing import Any

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO))

from services.agent_api.app import get_principal  # noqa: E402
from services.agent_api.routes_ui import MedicationTimeline, TimelineMedicine, TimelineRecordView  # noqa: E402
from services.agent_api.workflow import BANNER_NOT_RECORDED  # noqa: E402
from services.context.mapping import map_dispenses, map_requests, map_statements  # noqa: E402
from services.context.reconciliation import timeline  # noqa: E402
from tests.fhir_fake import FakeFHIR  # noqa: E402
from tests.unit.test_api import DOCTOR, body, build, draft  # noqa: E402

OUT = REPO / "web" / "src" / "test" / "fixtures"


def _check(fake: FakeFHIR, *drafts: dict[str, Any], **options: Any) -> dict[str, Any]:  # noqa: ANN401
    tc, _ = build(fake)
    tc.app.dependency_overrides[get_principal] = lambda: DOCTOR  # type: ignore[attr-defined]
    with tc:
        r = tc.post("/v1/checks", json=body(*drafts, **options), headers={"Idempotency-Key": "fixture"})
        r.raise_for_status()
        res: dict[str, Any] = r.json()
    # The fixture stands for a stored result (tests flip ``persisted`` when they need the other case).
    res["persisted"] = True
    res["banners"] = [b for b in res["banners"] if b != BANNER_NOT_RECORDED]
    res["id"] = "6f1c2a4e-1d2b-4c3a-9e8f-0a1b2c3d4e5f"
    res["workflow"] = []
    return res


def _timeline(fake: FakeFHIR) -> dict[str, Any]:
    _, state = build(fake)
    kb = state.registry.current()
    as_of = state.clock()
    fetched = asyncio.run(state.context.get("t1", "Patient/p1", as_of))
    res, inc = fetched.resources, fetched.included
    records = [
        *map_requests(res.get("MedicationRequest", []), inc),
        *map_dispenses(res.get("MedicationDispense", []), inc),
        *map_statements(res.get("MedicationStatement", []), inc),
    ]
    grace = Decimal(state.settings.thresholds.dispense_grace_period.value)
    items = timeline(records, state.normaliser(kb), as_of, grace)
    tl = MedicationTimeline(
        patient_ref="Patient/p1", as_of=as_of, history_available=True, grace_days=grace, kb_version=kb.info.version,
        kb_synthetic=kb.info.synthetic, banners=[],
        medicines=[
            TimelineMedicine(
                entry_id=t.entry.entry_id, display=t.entry.display, activity=t.entry.activity,
                evidence=sorted(t.entry.evidence), resolution=t.entry.resolution,
                ingredient_ids=sorted({c.ingredient_id for c in t.entry.components}),
                records=[TimelineRecordView(source=r.source, reference=r.reference, status=r.status,  # type: ignore[arg-type]
                                            date=r.date, validity_end=r.validity_end, days_supply=r.days_supply,
                                            covered_until=r.covered_until,
                                            classification=r.classification.value)
                         for r in t.records],
            )
            for t in items
        ],
    )
    out: dict[str, Any] = tl.model_dump(mode="json")
    return out


def _ui_config() -> dict[str, Any]:
    fake = FakeFHIR()
    tc, _ = build(fake)
    tc.app.dependency_overrides[get_principal] = lambda: DOCTOR  # type: ignore[attr-defined]
    with tc:
        cfg: dict[str, Any] = tc.get("/v1/config/ui").json()
    return cfg


def render() -> dict[str, str]:
    """File name → JSON text."""
    complete = _check(FakeFHIR(), draft("d1", "Synaspirin 75"), draft("d2", "Synamox 500"), draft("d3", "Synprazol 20"))
    drafts_only = FakeFHIR()
    drafts_only.timeout_on("Patient")
    degraded = _check(drafts_only, draft("d1", "Synfarin 5"), draft("d2", "Synaspirin 75"))
    files = {
        "check-response.json": complete,
        "check-degraded.json": degraded,
        "timeline.json": _timeline(FakeFHIR()),
        "ui-config.json": _ui_config(),
    }
    return {k: json.dumps(v, indent=2, sort_keys=True, ensure_ascii=False) + "\n" for k, v in files.items()}


def main(argv: list[str]) -> int:
    """Entry point."""
    rendered = render()
    if "--check" in argv:
        stale = [n for n, t in rendered.items() if not (OUT / n).exists() or (OUT / n).read_text(encoding="utf-8") != t]
        if stale:
            print(f"stale UI fixtures: {', '.join(stale)}; run: uv run python scripts/export_ui_fixtures.py",  # noqa: T201
                  file=sys.stderr)
            return 1
        return 0
    OUT.mkdir(parents=True, exist_ok=True)
    for name, text in rendered.items():
        (OUT / name).write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
