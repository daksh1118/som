"""``som-kb`` DB commands end to end (needs SOM_TEST_DATABASE_URL)."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from knowledge_base import cli
from services.common.config import get_settings
from tests.integration.conftest import DB_URL


@pytest.fixture
def cli_env(monkeypatch: pytest.MonkeyPatch, migrated: None) -> Iterator[None]:
    monkeypatch.setenv("SOM_DATABASE__URL", str(DB_URL))
    get_settings.cache_clear()
    yield
    get_settings.cache_clear()


def test_cli_import_list_and_self_approval_refused(
    cli_env: None, bundle_copy: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    manifest = bundle_copy / "release.yaml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace('"0.1.0-synthetic"', '"0.9.0-synthetic-cli"'), encoding="utf-8"
    )
    assert cli.main(["import", str(bundle_copy), "--user", "op-1"]) == 0
    rid = json.loads(capsys.readouterr().out)["release_id"]

    assert cli.main(["list"]) == 0
    assert "0.9.0-synthetic-cli" in capsys.readouterr().out

    # Same person as the importer → refused (four-eyes rule), exit code 2 + problem JSON.
    assert cli.main(["activate", rid, "--user", "op-1"]) == 2
    assert "approval-required" in capsys.readouterr().err


def test_cli_activation_runs_golden_gate(cli_env: None, bundle_copy: Path, capsys: pytest.CaptureFixture[str]) -> None:
    manifest = bundle_copy / "release.yaml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace('"0.1.0-synthetic"', '"0.9.1-synthetic-cli"'), encoding="utf-8"
    )
    assert cli.main(["import", str(bundle_copy), "--user", "op-1"]) == 0
    rid = json.loads(capsys.readouterr().out)["release_id"]
    assert cli.main(["activate", rid, "--user", "pharm-9"]) == 0
    out = json.loads(capsys.readouterr().out)
    assert out["gates"][0]["gate"] == "golden-suite"
    assert "cases passed" in out["gates"][0]["detail"]
    # Leave no committed active release behind for other tests.
    assert cli.main(["retire", rid, "--user", "op-1"]) == 0


def test_cli_activation_blocked_by_failing_gate(cli_env: None, bundle_copy: Path,
                                                capsys: pytest.CaptureFixture[str]) -> None:
    manifest = bundle_copy / "release.yaml"
    manifest.write_text(
        manifest.read_text(encoding="utf-8").replace('"0.1.0-synthetic"', '"0.9.2-synthetic-cli"'), encoding="utf-8"
    )
    # Remove the contraindicated clarithromycin–simvastatin record: golden case C02-003 must fail.
    ix = bundle_copy / "interactions.yaml"
    kept = [line for line in ix.read_text(encoding="utf-8").splitlines() if "ddi.syn.0001" not in line]
    ix.write_text("\n".join(kept) + "\n", encoding="utf-8")
    assert cli.main(["import", str(bundle_copy), "--user", "op-1"]) == 0
    rid = json.loads(capsys.readouterr().out)["release_id"]
    assert cli.main(["activate", rid, "--user", "pharm-9"]) == 2
    err = capsys.readouterr().err
    assert "golden-suite" in err and "C02-003" in err
    assert cli.main(["retire", rid, "--user", "op-1"]) == 0
