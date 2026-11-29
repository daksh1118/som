from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from knowledge_base import cli
from knowledge_base.adapters.base import merge_contents
from knowledge_base.adapters.commercial_stub import CommercialKBAdapter
from knowledge_base.adapters.criteria import CriteriaAdapter
from knowledge_base.adapters.ddinter2 import DDInter2Adapter
from knowledge_base.domain import KBBundle, KBContent
from services.common.errors import KBIntegrityError

REPO = Path(__file__).resolve().parents[2]


# ----------------------------------------------------------------------- CLI

def test_cli_validate(fixture_dir: Path, bundle: KBBundle, capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["validate", str(fixture_dir)]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["checksum"] == bundle.checksum
    assert out["synthetic"] is True


def test_cli_validate_failure_prints_problem(bundle_copy: Path, capsys: pytest.CaptureFixture[str]) -> None:
    (bundle_copy / "ingredients.yaml").unlink()
    assert cli.main(["validate", str(bundle_copy)]) == 2
    problem = json.loads(capsys.readouterr().err)
    assert problem["type"].endswith("/kb-integrity")
    assert "ingredients.yaml: required" in problem["problems"]


def test_cli_schema_check_and_print(capsys: pytest.CaptureFixture[str]) -> None:
    assert cli.main(["schema", "--check"]) == 0
    assert cli.main(["schema"]) == 0
    assert '"$schema"' in capsys.readouterr().out


def test_cli_schema_check_detects_drift(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    stale = tmp_path / "s.json"
    stale.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(cli, "BUNDLE_SCHEMA_PATH", stale)
    assert cli.main(["schema", "--check"]) == 1
    assert cli.main(["schema", "--write"]) == 0
    assert cli.main(["schema", "--check"]) == 0


def test_cli_requires_command() -> None:
    with pytest.raises(SystemExit):
        cli.main([])


# ----------------------------------------------------------------------- adapters

def test_unlicensed_adapters_refuse_to_guess(tmp_path: Path) -> None:
    for adapter in (DDInter2Adapter(), CommercialKBAdapter("fdb")):
        assert adapter.licence_verified is False
        with pytest.raises(NotImplementedError):
            adapter.load(tmp_path)


def test_criteria_adapter_reads_yaml(tmp_path: Path) -> None:
    (tmp_path / "acb.yaml").write_text(
        "- {id: c1, criteria_set: acb, severity: minor, citation: SYNTHETIC-x,"
        " logic_json: {type: ingredient_score, ingredient_id: i, score: 1}}\n",
        encoding="utf-8",
    )
    (tmp_path / "empty.yaml").write_text("", encoding="utf-8")
    content = CriteriaAdapter().load(tmp_path)
    assert [r.id for r in content.criteria_rules] == ["c1"]


def test_criteria_adapter_missing_dir(tmp_path: Path) -> None:
    with pytest.raises(KBIntegrityError):
        CriteriaAdapter().load(tmp_path / "nope")


def test_merge_contents(bundle: KBBundle) -> None:
    extra = KBContent(ingredients=(), criteria_rules=bundle.content.criteria_rules[:1])
    merged = merge_contents([bundle.content, extra])
    assert len(merged.criteria_rules) == len(bundle.content.criteria_rules) + 1
    assert merged.ingredients == bundle.content.ingredients
    with pytest.raises(KBIntegrityError):
        merge_contents([])


# ----------------------------------------------------------------------- offline migration

def test_migration_renders_offline_with_immutability_triggers() -> None:
    result = subprocess.run(
        [sys.executable, "-m", "alembic", "upgrade", "head", "--sql"],
        cwd=REPO, capture_output=True, text=True, check=True,
        env={"PATH": "", "SYSTEMROOT": os.environ.get("SYSTEMROOT", "")},
    )
    sql = result.stdout
    assert "CREATE SCHEMA IF NOT EXISTS kb" in sql
    assert "CREATE EXTENSION IF NOT EXISTS pg_trgm" in sql
    assert "uq_release_single_active" in sql
    for table in ("ingredient", "product", "product_ingredient", "interaction", "allergy_class",
                  "drug_disease", "renal_rule", "hepatic_rule", "dose_limit", "criteria_rule", "crosswalk"):
        assert f"CREATE TABLE kb.{table} " in sql
        assert f"{table}_insert_guard BEFORE INSERT" in sql
        assert f"{table}_immutable BEFORE UPDATE OR DELETE OR TRUNCATE" in sql
    assert "CREATE TRIGGER release_guard" in sql


def test_migration_ddl_matches_models() -> None:
    """The frozen DDL in 0001 must equal what the current models would generate."""
    import importlib.util  # noqa: PLC0415

    from sqlalchemy.dialects import postgresql  # noqa: PLC0415
    from sqlalchemy.schema import CreateIndex, CreateTable  # noqa: PLC0415

    from knowledge_base.models import KBBase  # noqa: PLC0415

    spec = importlib.util.spec_from_file_location("m0001", REPO / "migrations" / "versions" / "0001_kb_schema.py")
    assert spec is not None
    assert spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    def norm(s: str) -> str:
        return " ".join(s.split())

    d = postgresql.dialect()  # type: ignore[no-untyped-call]
    expected: list[str] = []
    for t in KBBase.metadata.sorted_tables:
        expected.append(norm(str(CreateTable(t).compile(dialect=d))))
        expected.extend(norm(str(CreateIndex(ix).compile(dialect=d))) for ix in t.indexes)
    assert sorted(norm(s) for s in module.DDL) == sorted(expected)  # index order within a table is a set
