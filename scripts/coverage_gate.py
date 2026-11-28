"""Per-package coverage gate (specification §QUALITY: rule engine and normaliser ≥ 90 % lines, ≥ 85 % branches).

Usage: ``python scripts/coverage_gate.py coverage.json`` after ``pytest --cov --cov-report=json``.
Exit status 1 if any gated package is below its thresholds.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

GATES: dict[str, tuple[float, float]] = {
    "services/rule_engine/": (90.0, 85.0),
    "services/normalizer/": (90.0, 85.0),
}


def main(argv: list[str]) -> int:
    """Check gates; print a table."""
    data = json.loads(Path(argv[1] if len(argv) > 1 else "coverage.json").read_text(encoding="utf-8"))
    failed = False
    for prefix, (min_lines, min_branches) in GATES.items():
        stmts = covered = branches = covered_br = 0
        for name, f in data["files"].items():
            if not name.replace("\\", "/").startswith(prefix):
                continue
            s = f["summary"]
            stmts += s["num_statements"]
            covered += s["covered_lines"]
            branches += s.get("num_branches", 0)
            covered_br += s.get("covered_branches", 0)
        line_pct = 100.0 * covered / stmts if stmts else 100.0
        br_pct = 100.0 * covered_br / branches if branches else 100.0
        ok = line_pct >= min_lines and br_pct >= min_branches
        failed |= not ok
        print(f"{'PASS' if ok else 'FAIL'} {prefix:<24} lines {line_pct:6.2f}% (>= {min_lines})  "  # noqa: T201
              f"branches {br_pct:6.2f}% (>= {min_branches})")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
