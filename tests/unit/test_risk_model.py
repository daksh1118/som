"""Hospital-trained risk model: features, sealed artefact, training, shadow isolation (ADR-0016)."""

from __future__ import annotations

import json
import random
import uuid
from pathlib import Path

import pytest

from knowledge_base.memory import InMemoryKB
from services.agent_api.app import get_principal, load_shadow_scorer
from services.common.config import Environment, RiskModelSettings, Settings
from services.common.errors import ConfigurationError
from services.risk_model import synthetic
from services.risk_model.cli import main
from services.risk_model.features import FEATURE_NAMES, FEATURE_SET_VERSION, extract
from services.risk_model.model import Metrics, ModelRejectedError, RiskModel, TrainingInfo, load
from services.risk_model.shadow import ShadowScorer
from services.rule_engine.engine import evaluate
from services.rule_engine.policy import load_policy
from tests.fhir_fake import FakeFHIR
from tests.unit.test_api import DOCTOR, body, build, draft

POLICY = load_policy()


def hand_model(*, synthetic_data: bool = True, **coef: float) -> RiskModel:
    """A small hand-written model (no ML library needed)."""
    n = len(FEATURE_NAMES)
    return RiskModel(
        name="test-model", version="1", outcome="test outcome", feature_set_version=FEATURE_SET_VERSION,
        feature_names=FEATURE_NAMES, means=(0.0,) * n, scales=(1.0,) * n,
        coefficients=tuple(coef.get(f, 0.0) for f in FEATURE_NAMES), intercept=-3.0,
        band_medium=0.1, band_high=0.3,
        training=TrainingInfo(rows=1000, positives=100, data_sha256="0" * 64, synthetic=synthetic_data,
                              trained_at="2026-12-01T00:00:00+00:00", trained_by="test", seed=1, library="hand"),
        metrics=Metrics(test_rows=250, auroc=0.7, brier=0.1, observed_rate_by_band={}, calibration=[]),
    ).sealed()


def save(model: RiskModel, path: Path) -> Path:
    path.write_text(model.model_dump_json(), encoding="utf-8")
    return path


# --- features ---

def test_features_are_complete_generic_and_identifier_free(kb: InMemoryKB) -> None:
    inp, _ = synthetic.case(random.Random(3), kb, 0)  # noqa: S311
    f = extract(inp, kb, POLICY.policy, evaluate(inp, kb, POLICY))
    assert tuple(f) == FEATURE_NAMES and all(isinstance(v, float) for v in f.values())
    assert f["n_medicines"] == len(inp.medications)
    assert f["age_decades"] == float(inp.patient.age_years or 0) / 10
    assert sum(f[f"atc_{g}"] for g in "ABCDGHJLMNPRSV") >= 1  # medicines enter via ATC class only
    text = json.dumps(f)
    assert "prd." not in text and "ing." not in text and "Patient" not in text


def test_features_without_rule_result_or_labs(kb: InMemoryKB) -> None:
    inp, _ = synthetic.case(random.Random(4), kb, 0)  # noqa: S311
    no_labs = inp.model_copy(update={"patient": inp.patient.model_copy(update={"labs_available": False})})
    f = extract(no_labs, kb, POLICY.policy, None)
    assert f["egfr_missing"] == 1.0 and f["rule_findings"] == 0.0


# --- sealed artefact ---

def test_score_is_explainable_and_banded(kb: InMemoryKB) -> None:
    model = hand_model(n_medicines=0.4, age_80_plus=1.0)
    inp, _ = synthetic.case(random.Random(5), kb, 0)  # noqa: S311
    feats = extract(inp, kb, POLICY.policy, None) | {"n_medicines": 8.0, "age_80_plus": 1.0}
    s = model.score(feats)
    assert 0 < s.probability < 1 and s.band == "high"  # -3 + 3.2 + 1 → p ≈ 0.77
    assert [n for n, _ in s.top_factors] == ["n_medicines", "age_80_plus"]
    assert s.model_id.startswith("test-model@1#")
    assert model.score(dict.fromkeys(FEATURE_NAMES, 0.0)).band == "low"


def test_load_verifies_checksum_feature_set_and_synthetic_flag(tmp_path: Path) -> None:
    good = save(hand_model(), tmp_path / "m.json")
    assert load(good, allow_synthetic=True).checksum
    with pytest.raises(ModelRejectedError, match="synthetic"):
        load(good, allow_synthetic=False)
    tampered = json.loads(good.read_text())
    tampered["intercept"] = 5.0
    (tmp_path / "t.json").write_text(json.dumps(tampered))
    with pytest.raises(ModelRejectedError, match="checksum"):
        load(tmp_path / "t.json", allow_synthetic=True)
    other = hand_model().model_copy(update={"feature_set_version": "rf-0"}).sealed()
    with pytest.raises(ModelRejectedError, match="feature set"):
        load(save(other, tmp_path / "o.json"), allow_synthetic=True)
    (tmp_path / "bad.json").write_text("{not json")
    with pytest.raises(ModelRejectedError, match="unreadable"):
        load(tmp_path / "bad.json", allow_synthetic=True)


def test_model_rejects_inconsistent_parameters() -> None:
    with pytest.raises(ValueError, match="match feature_names"):
        RiskModel.model_validate(hand_model().model_dump() | {"means": [0.0]})
    with pytest.raises(ValueError, match="band_medium"):
        RiskModel.model_validate(hand_model().model_dump() | {"band_medium": 0.5, "band_high": 0.4})


# --- training (needs the ml dependency group) ---

def test_train_end_to_end_on_synthetic_cases(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    pytest.importorskip("sklearn")
    cases, out = tmp_path / "cases.jsonl", tmp_path / "model.json"
    assert main(["synth", "--out", str(cases), "--n", "800", "--seed", "11"]) == 0
    assert main(["train", "--data", str(cases), "--out", str(out), "--version", "0.0.1",
                 "--outcome", "synthetic event", "--trained-by", "test"]) == 0
    card = capsys.readouterr().out
    assert "SYNTHETIC DATA" in card and "AUROC" in card
    model = load(out, allow_synthetic=True)
    assert model.training.rows == 800 and model.training.synthetic
    assert model.metrics.auroc > 0.65  # the invented signal is learnable
    assert main(["show", "--model", str(out)]) == 0


def test_training_refuses_too_little_or_bad_data(tmp_path: Path, kb: InMemoryKB) -> None:
    pytest.importorskip("sklearn")
    small = tmp_path / "small.jsonl"
    synthetic.write(kb, small, 50)
    assert main(["train", "--data", str(small), "--out", str(tmp_path / "x.json"), "--version", "1",
                 "--outcome", "o", "--trained-by", "t"]) == 2
    bad = tmp_path / "bad.jsonl"
    bad.write_text(json.dumps({"input": {}, "outcome": 1}) + "\n")
    assert main(["train", "--data", str(bad), "--out", str(tmp_path / "x.json"), "--version", "1",
                 "--outcome", "o", "--trained-by", "t"]) == 2
    assert not (tmp_path / "x.json").exists()


# --- shadow isolation ---

async def test_shadow_never_raises_and_counts_when_it_cannot_save(kb: InMemoryKB) -> None:
    inp, _ = synthetic.case(random.Random(6), kb, 0)  # noqa: S311
    scorer = ShadowScorer(hand_model(), lambda: None)
    scorer.observe("t1", uuid.uuid4(), inp, kb, POLICY.policy, evaluate(inp, kb, POLICY))
    await scorer.drain()
    broken = ShadowScorer(hand_model().model_copy(update={"feature_names": ("missing",)}), lambda: None)
    broken.observe("t1", uuid.uuid4(), inp, kb, POLICY.policy, evaluate(inp, kb, POLICY))  # must not raise
    assert not broken.pending


def test_startup_loads_or_skips_the_model(tmp_path: Path) -> None:
    _, state = build(FakeFHIR())
    path = save(hand_model(), tmp_path / "m.json")
    on = Settings(risk_model=RiskModelSettings(path=path, allow_synthetic=True))
    assert load_shadow_scorer(state, on) is not None
    refused = Settings(risk_model=RiskModelSettings(path=path))  # synthetic model, not allowed
    assert load_shadow_scorer(state, refused) is None
    assert load_shadow_scorer(state, Settings()) is None


def test_production_refuses_synthetic_risk_models() -> None:
    s = Settings(environment=Environment.PRODUCTION, risk_model=RiskModelSettings(allow_synthetic=True))
    with pytest.raises(ConfigurationError, match=r"risk_model\.allow_synthetic"):
        s.assert_safe_for_environment()


def test_check_response_never_carries_the_score() -> None:
    tc, state = build(FakeFHIR())
    state.risk = ShadowScorer(hand_model(), lambda: None)
    tc.app.dependency_overrides[get_principal] = lambda: DOCTOR  # type: ignore[attr-defined]
    with tc:
        r = tc.post("/v1/checks", json=body(draft("d1", "Synaspirin 75")), headers={"Idempotency-Key": "k-risk"})
    assert r.status_code == 200
    text = r.text.lower()
    assert "risk_score" not in text and "probability" not in text and "shadow" not in text
