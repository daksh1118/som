from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import pytest

from knowledge_base.domain import KBBundle
from knowledge_base.loader import load_bundle_from_directory, parse_yaml
from services.common.errors import KBIntegrityError


def test_fixture_loads_and_is_labelled_synthetic(bundle: KBBundle) -> None:
    assert bundle.manifest.synthetic is True
    assert bundle.manifest.label == "SYNTHETIC — NOT FOR CLINICAL USE"
    assert len(bundle.checksum) == 64
    assert len(bundle.content.ingredients) >= 15


def test_loading_is_deterministic(fixture_dir: Path, bundle: KBBundle) -> None:
    assert load_bundle_from_directory(fixture_dir).checksum == bundle.checksum


def test_yaml_floats_are_decimal_and_timestamps_stay_strings() -> None:
    doc = parse_yaml("a: 0.1\nb: 2026-11-28T00:00:00Z\nc: 1_000.5\n")
    assert doc["a"] == Decimal("0.1")
    assert isinstance(doc["a"], Decimal)
    assert doc["b"] == "2026-11-28T00:00:00Z"
    assert doc["c"] == Decimal("1000.5")


def test_yaml_rejects_python_tags() -> None:
    import yaml  # noqa: PLC0415

    with pytest.raises(yaml.YAMLError):
        parse_yaml("!!python/object/apply:os.system ['echo hi']")


def test_missing_directory() -> None:
    with pytest.raises(KBIntegrityError, match="not found"):
        load_bundle_from_directory(Path("does/not/exist"))


def test_missing_manifest(bundle_copy: Path) -> None:
    (bundle_copy / "release.yaml").unlink()
    with pytest.raises(KBIntegrityError, match=r"release\.yaml"):
        load_bundle_from_directory(bundle_copy)


def test_missing_ingredients_and_unexpected_file(bundle_copy: Path) -> None:
    (bundle_copy / "ingredients.yaml").unlink()
    (bundle_copy / "notes.yaml").write_text("[]", encoding="utf-8")
    with pytest.raises(KBIntegrityError) as exc:
        load_bundle_from_directory(bundle_copy)
    assert "ingredients.yaml: required" in exc.value.problems
    assert "notes.yaml: unexpected file in bundle" in exc.value.problems


def test_schema_errors_are_located(bundle_copy: Path) -> None:
    (bundle_copy / "interactions.yaml").write_text(
        "- {id: x, ingredient_a: ing.warfarin, ingredient_b: ing.aspirin, severity: catastrophic,"
        " mechanism: m, management: g, evidence_level: probable, source_ref: SYNTHETIC}\n",
        encoding="utf-8",
    )
    with pytest.raises(KBIntegrityError) as exc:
        load_bundle_from_directory(bundle_copy)
    assert any(p.startswith("interactions.yaml: 0/severity") for p in exc.value.problems)


def test_empty_optional_table_file_allowed(bundle_copy: Path) -> None:
    (bundle_copy / "crosswalk.yaml").write_text("# none\n", encoding="utf-8")
    assert load_bundle_from_directory(bundle_copy).content.crosswalk == ()


def test_optional_table_file_may_be_absent(bundle_copy: Path) -> None:
    (bundle_copy / "hepatic_rules.yaml").unlink()
    assert load_bundle_from_directory(bundle_copy).content.hepatic_rules == ()


def test_model_level_errors_reported(bundle_copy: Path) -> None:
    # Passes the JSON Schema but fails a model validator (identical ingredients).
    (bundle_copy / "interactions.yaml").write_text(
        "- {id: x, ingredient_a: ing.warfarin, ingredient_b: ing.warfarin, severity: major,"
        " mechanism: m, management: g, evidence_level: probable, source_ref: SYNTHETIC}\n",
        encoding="utf-8",
    )
    with pytest.raises(KBIntegrityError, match="model validation") as exc:
        load_bundle_from_directory(bundle_copy)
    assert any("distinct" in p for p in exc.value.problems)


def test_integrity_errors_surface(bundle_copy: Path) -> None:
    with (bundle_copy / "dose_limits.yaml").open("a", encoding="utf-8") as fh:
        fh.write("- {ingredient_id: ing.ghost, route: oral, age_group: adult, max_daily: 1, unit_ucum: mg,"
                 " source_ref: SYNTHETIC-x}\n")
    with pytest.raises(KBIntegrityError, match="integrity") as exc:
        load_bundle_from_directory(bundle_copy)
    assert "dose_limits: unknown ingredient_id ing.ghost" in exc.value.problems
