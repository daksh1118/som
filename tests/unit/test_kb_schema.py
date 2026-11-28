from __future__ import annotations

from knowledge_base.domain import CONTENT_TABLES
from knowledge_base.schemas import BUNDLE_SCHEMA_PATH, generate_bundle_schema, load_bundle_schema, render_bundle_schema


def test_committed_schema_matches_models() -> None:
    """Fails if domain.py changed without regenerating the schema (`som-kb schema --write`)."""
    assert BUNDLE_SCHEMA_PATH.read_text(encoding="utf-8") == render_bundle_schema()


def test_schema_has_definition_per_file() -> None:
    defs = load_bundle_schema()["$defs"]
    assert "release" in defs
    for table in CONTENT_TABLES:
        assert defs[table]["type"] == "array"


def test_schema_is_draft_2020_12() -> None:
    assert generate_bundle_schema()["$schema"] == "https://json-schema.org/draft/2020-12/schema"
