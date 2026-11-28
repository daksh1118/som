"""Load a KB bundle from a directory of YAML files.

Directory layout::

    <bundle>/release.yaml            manifest (ReleaseManifest)
    <bundle>/<table>.yaml            one list of rows per content table (optional if empty)

Pipeline: safe YAML parse (no timestamp coercion, floats → Decimal) → JSON Schema
validation (committed schema) → Pydantic parse → integrity checks → checksum.
Every problem is collected and reported together; nothing is partially loaded.
"""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

import jsonschema
import yaml
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from knowledge_base.bundle import build_bundle
from knowledge_base.domain import CONTENT_TABLES, KBBundle, KBContent, ReleaseManifest
from knowledge_base.schemas import load_bundle_schema
from services.common.errors import KBIntegrityError

MANIFEST_FILE = "release.yaml"


class _KBYamlLoader(yaml.SafeLoader):
    """SafeLoader variant: timestamps stay strings, floats become Decimal (no binary rounding)."""


_KBYamlLoader.yaml_implicit_resolvers = {
    k: [(tag, rx) for tag, rx in v if tag != "tag:yaml.org,2002:timestamp"]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()
}


def _construct_decimal(loader: yaml.SafeLoader, node: yaml.ScalarNode) -> Decimal:
    return Decimal(loader.construct_scalar(node).replace("_", ""))


_KBYamlLoader.add_constructor("tag:yaml.org,2002:float", _construct_decimal)


def _is_number(_checker: object, instance: object) -> bool:
    return isinstance(instance, (int, float, Decimal)) and not isinstance(instance, bool)


_VALIDATOR_CLS = jsonschema.validators.extend(  # type: ignore[no-untyped-call]
    Draft202012Validator,
    type_checker=Draft202012Validator.TYPE_CHECKER.redefine("number", _is_number),
)


def parse_yaml(text: str) -> Any:  # noqa: ANN401 (arbitrary YAML document)
    """Parse KB YAML safely (see :class:`_KBYamlLoader`)."""
    # SafeLoader subclass: no Python object construction (verified by test_yaml_rejects_python_tags).
    return yaml.load(text, Loader=_KBYamlLoader)  # noqa: S506  # nosec B506


def _validator_for(schema: dict[str, Any], definition: str) -> jsonschema.protocols.Validator:
    sub = {"$schema": schema["$schema"], "$defs": schema["$defs"], "$ref": f"#/$defs/{definition}"}
    validator: jsonschema.protocols.Validator = _VALIDATOR_CLS(sub)
    return validator


def _schema_errors(doc: Any, schema: dict[str, Any], definition: str, file: str) -> list[str]:  # noqa: ANN401
    validator = _validator_for(schema, definition)
    return [
        f"{file}: {'/'.join(str(x) for x in err.absolute_path) or '<root>'}: {err.message}"
        for err in sorted(validator.iter_errors(doc), key=lambda e: list(map(str, e.absolute_path)))
    ]


def load_bundle_from_directory(path: Path) -> KBBundle:
    """Load, validate and checksum the bundle in ``path``.

    Raises:
        KBIntegrityError: on any I/O, schema, model or referential problem (all listed).
    """
    if not path.is_dir():
        raise KBIntegrityError("KB bundle directory not found", [str(path.name)])
    schema = load_bundle_schema()
    problems: list[str] = []
    raw: dict[str, Any] = {}

    manifest_path = path / MANIFEST_FILE
    if not manifest_path.is_file():
        raise KBIntegrityError("KB bundle has no release.yaml", [MANIFEST_FILE])
    manifest_doc = parse_yaml(manifest_path.read_text(encoding="utf-8"))
    problems += _schema_errors(manifest_doc, schema, "release", MANIFEST_FILE)

    known = {MANIFEST_FILE, *(f"{t}.yaml" for t in CONTENT_TABLES)}
    for extra in sorted(p.name for p in path.glob("*.yaml") if p.name not in known):
        problems.append(f"{extra}: unexpected file in bundle")

    for table in CONTENT_TABLES:
        file = path / f"{table}.yaml"
        if not file.is_file():
            continue
        doc = parse_yaml(file.read_text(encoding="utf-8"))
        doc = [] if doc is None else doc
        problems += _schema_errors(doc, schema, table, file.name)
        raw[table] = doc

    if "ingredients" not in raw:
        problems.append("ingredients.yaml: required")
    if problems:
        raise KBIntegrityError("KB bundle failed schema validation", problems)

    try:
        manifest = ReleaseManifest.model_validate(manifest_doc)
        content = KBContent.model_validate(raw)
    except ValidationError as exc:
        raise KBIntegrityError(
            "KB bundle failed model validation",
            [f"{'/'.join(map(str, e['loc']))}: {e['msg']}" for e in exc.errors()],
        ) from exc
    return build_bundle(manifest, content)
