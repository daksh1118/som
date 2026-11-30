"""Write the agent API's OpenAPI document to web/openapi.json (the SMART app's typed client source).

Usage: ``uv run python scripts/export_openapi.py [--check]``. ``--check`` fails if the file is stale (CI).
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

from services.agent_api.app import create_app

OUT = Path(__file__).resolve().parents[1] / "web" / "openapi.json"


def render() -> str:
    """Deterministic OpenAPI JSON text."""
    return json.dumps(create_app().openapi(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def main(argv: list[str]) -> int:
    """Entry point."""
    text = render()
    if "--check" in argv:
        if not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
            print("web/openapi.json is stale; run: uv run python scripts/export_openapi.py", file=sys.stderr)  # noqa: T201
            return 1
        return 0
    OUT.write_text(text, encoding="utf-8")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
