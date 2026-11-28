"""JSON Schemas for KB bundle files.

The Pydantic models in :mod:`knowledge_base.domain` are the single source of truth. The
JSON Schema committed at ``knowledge_base/rules/schemas/kb_bundle.schema.json`` is
generated from them, so external tools (CI, KB authoring, pharmacists' editors) can
validate bundle files without Python. A unit test fails if the committed file drifts
from the models.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter

from knowledge_base.domain import CONTENT_TABLES, KBContent, ReleaseManifest

SCHEMA_DIR = Path(__file__).resolve().parent / "rules" / "schemas"
BUNDLE_SCHEMA_PATH = SCHEMA_DIR / "kb_bundle.schema.json"
SCHEMA_ID = "https://som.health/schemas/kb_bundle.schema.json"


def generate_bundle_schema() -> dict[str, Any]:
    """Build the bundle JSON Schema (Draft 2020-12) from the domain models.

    ``$defs`` holds one entry per file: ``release`` (the manifest, ``release.yaml``) and
    one ``<table>`` entry per content table (``<table>.yaml``, a list of rows).
    """
    defs: dict[str, Any] = {}
    tables: dict[str, Any] = {}

    manifest_schema = TypeAdapter(ReleaseManifest).json_schema(ref_template="#/$defs/{model}")
    defs.update(manifest_schema.pop("$defs", {}))
    defs["ReleaseManifest"] = manifest_schema

    for table in CONTENT_TABLES:
        annotation = KBContent.model_fields[table].annotation
        row_type = annotation.__args__[0]  # type: ignore[union-attr]  # tuple[Row, ...]
        row_schema = TypeAdapter(row_type).json_schema(ref_template="#/$defs/{model}")
        defs.update(row_schema.pop("$defs", {}))
        defs[row_type.__name__] = row_schema
        tables[table] = {"type": "array", "items": {"$ref": f"#/$defs/{row_type.__name__}"}}

    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": SCHEMA_ID,
        "title": "SOM Polypharmacy KB bundle",
        "description": "Generated from knowledge_base/domain.py — do not edit by hand. "
        "Regenerate with: som-kb schema --write",
        "$defs": {**defs, "release": {"$ref": "#/$defs/ReleaseManifest"}, **tables},
    }


def render_bundle_schema() -> str:
    """Deterministic text form of the schema (for writing and drift comparison)."""
    return json.dumps(generate_bundle_schema(), indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def load_bundle_schema() -> dict[str, Any]:
    """Read the committed bundle schema."""
    schema: dict[str, Any] = json.loads(BUNDLE_SCHEMA_PATH.read_text(encoding="utf-8"))
    return schema
