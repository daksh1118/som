"""``som-risk``: make synthetic cases, train a model, show a model card, compare with outcomes.

    som-risk synth --out cases.jsonl --n 3000
    som-risk train --data cases.jsonl --out model.json --name som-risk --version 0.1.0 \\
                   --outcome "TODO(clinical-review): outcome definition" --trained-by "team"
    som-risk show --model model.json
    som-risk compare --model model.json --data held_back.jsonl [--json-out report.json]
    som-risk compare --from-db --tenant hospital-a --outcomes outcomes.jsonl [--since 2027-01-01]
"""

from __future__ import annotations

import argparse
import asyncio
import datetime as dt
import json
import sys
from pathlib import Path

from knowledge_base.loader import load_bundle_from_directory
from knowledge_base.memory import InMemoryKB
from services.common.config import get_settings
from services.common.db import create_engine, session_factory
from services.risk_model import compare, synthetic
from services.risk_model.model import ModelRejectedError, load
from services.risk_model.train import TrainingDataError, featurise, fit, model_card
from services.rule_engine.policy import load_policy

#: TODO(clinical-review): band cut-offs are placeholders for the pipeline.
DEFAULT_BAND_MEDIUM = 0.10
DEFAULT_BAND_HIGH = 0.30


def _kb(path: Path | None) -> InMemoryKB:
    return InMemoryKB.from_bundle(load_bundle_from_directory(path or get_settings().kb.bundle_dir), "training")


def main(argv: list[str] | None = None) -> int:
    """Entry point. Exit codes: 0 ok, 2 bad input or rejected model."""
    ap = argparse.ArgumentParser(prog="som-risk", description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("synth", help="write made-up training cases (pipeline testing only)")
    s.add_argument("--out", type=Path, required=True)
    s.add_argument("--n", type=int, default=3000)
    s.add_argument("--seed", type=int, default=7)
    s.add_argument("--kb-dir", type=Path)
    t = sub.add_parser("train", help="train and seal a model")
    t.add_argument("--data", type=Path, required=True)
    t.add_argument("--out", type=Path, required=True)
    t.add_argument("--name", default="som-risk")
    t.add_argument("--version", required=True)
    t.add_argument("--outcome", required=True, help="what the model predicts, in words")
    t.add_argument("--trained-by", required=True, help="team or role (not a patient identifier)")
    t.add_argument("--band-medium", type=float, default=DEFAULT_BAND_MEDIUM)
    t.add_argument("--band-high", type=float, default=DEFAULT_BAND_HIGH)
    t.add_argument("--seed", type=int, default=7)
    t.add_argument("--kb-dir", type=Path, help="KB bundle directory (default: configured bundle)")
    sh = sub.add_parser("show", help="print a model card")
    sh.add_argument("--model", type=Path, required=True)
    c = sub.add_parser("compare", help="score against real outcomes and against the rule warnings")
    c.add_argument("--model", type=Path, help="model file (with --data)")
    c.add_argument("--data", type=Path, help="labelled cases the model was not trained on")
    c.add_argument("--from-db", action="store_true", help="use saved shadow scores (SOM_DATABASE__URL)")
    c.add_argument("--tenant", help="tenant id (with --from-db)")
    c.add_argument("--outcomes", type=Path, help='JSON Lines {"check_run_id": ..., "outcome": 0|1}')
    c.add_argument("--since", type=dt.date.fromisoformat, help="first day of scores to include")
    c.add_argument("--until", type=dt.date.fromisoformat, help="day after the last day to include")
    c.add_argument("--json-out", type=Path, help="also write the report as JSON")
    c.add_argument("--kb-dir", type=Path)
    a = ap.parse_args(argv)

    if a.cmd == "synth":
        pos = synthetic.write(_kb(a.kb_dir), a.out, a.n, a.seed)
        print(f"wrote {a.n} synthetic cases ({pos} with the outcome) to {a.out}")  # noqa: T201
        return 0
    if a.cmd == "train":
        try:
            data = featurise(a.data, _kb(a.kb_dir), load_policy())
            model = fit(data, name=a.name, version=a.version, outcome=a.outcome, band_medium=a.band_medium,
                        band_high=a.band_high, trained_by=a.trained_by, seed=a.seed)
        except (TrainingDataError, ValueError) as exc:
            print(f"training refused: {exc}", file=sys.stderr)  # noqa: T201
            return 2
        a.out.write_text(model.model_dump_json(indent=2) + "\n", encoding="utf-8")
        print(model_card(model))  # noqa: T201
        return 0
    if a.cmd == "compare":
        return _compare(a)
    try:
        model = load(a.model, allow_synthetic=True)
    except ModelRejectedError as exc:
        print(f"model rejected: {exc}", file=sys.stderr)  # noqa: T201
        return 2
    print(model_card(model))  # noqa: T201
    return 0


def _day(d: dt.date | None) -> dt.datetime | None:
    return None if d is None else dt.datetime.combine(d, dt.time(), tzinfo=dt.UTC)


def _compare(a: argparse.Namespace) -> int:
    try:
        if a.from_db:
            if not a.tenant or not a.outcomes:
                print("--from-db needs --tenant and --outcomes", file=sys.stderr)  # noqa: T201
                return 2
            outcomes = compare.read_outcomes(a.outcomes)
            engine = create_engine(get_settings().database)

            async def run() -> list[tuple[list[compare.Record], compare.Source]]:
                try:
                    return await compare.from_shadow(session_factory(engine), a.tenant, outcomes,
                                                     since=_day(a.since), until=_day(a.until))
                finally:
                    await engine.dispose()

            groups = asyncio.run(run())
            if not groups:
                print("no saved shadow scores matched the outcomes", file=sys.stderr)  # noqa: T201
                return 2
        else:
            if not a.model or not a.data:
                print("compare needs --model and --data, or --from-db", file=sys.stderr)  # noqa: T201
                return 2
            groups = [compare.from_cases(a.data, load(a.model, allow_synthetic=True), _kb(a.kb_dir), load_policy())]
        reports = [compare.build(records, source) for records, source in groups]
    except (compare.ComparisonDataError, TrainingDataError, ModelRejectedError, OSError) as exc:
        print(f"comparison refused: {exc}", file=sys.stderr)  # noqa: T201
        return 2
    if a.json_out:
        a.json_out.write_text(json.dumps(reports, indent=2) + "\n", encoding="utf-8")
    print(compare.render_all(reports))  # noqa: T201
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
