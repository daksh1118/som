from __future__ import annotations

import pytest
from pydantic import SecretStr

from services.common.config import (
    ClinicalThresholds,
    ConfiguredThreshold,
    Environment,
    KBSettings,
    Settings,
    TelemetrySettings,
    get_settings,
)
from services.common.errors import ConfigurationError


def test_every_threshold_has_provenance_and_is_unreviewed_by_default() -> None:
    thresholds = ClinicalThresholds()
    for name in ClinicalThresholds.model_fields:
        t = getattr(thresholds, name)
        assert isinstance(t, ConfiguredThreshold)
        assert t.source_ref, name
        assert t.unit, name
        assert t.clinically_reviewed is False, f"{name} must not claim review by default"


def test_spec_default_values() -> None:
    t = ClinicalThresholds()
    assert str(t.creatinine_max_age.value) == "90"
    assert str(t.dispense_grace_period.value) == "30"
    assert str(t.normaliser_min_confidence.value) == "0.85"
    assert str(t.acb_flag_score.value) == "3"
    assert (str(t.polypharmacy_count.value), str(t.hyperpolypharmacy_count.value)) == ("5", "10")


def test_env_overrides(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SOM_ENVIRONMENT", "staging")
    monkeypatch.setenv("SOM_KB__RELOAD_POLL_SECONDS", "2.5")
    s = Settings()
    assert s.environment is Environment.STAGING
    assert s.kb.reload_poll_seconds == 2.5


def test_non_production_is_permissive() -> None:
    Settings(environment=Environment.LOCAL).assert_safe_for_environment()


def test_production_interlocks_reject_unsafe_defaults() -> None:
    s = Settings(environment=Environment.PRODUCTION, kb=KBSettings(source="directory", allow_synthetic=True))
    with pytest.raises(ConfigurationError) as exc:
        s.assert_safe_for_environment()
    detail = exc.value.detail
    assert "allow_synthetic" in detail
    assert "kb.source" in detail
    assert "patient_id_hash_key" in detail


def test_production_accepts_safe_config() -> None:
    s = Settings(
        environment=Environment.PRODUCTION,
        kb=KBSettings(source="database", allow_synthetic=False),
        telemetry=TelemetrySettings(patient_id_hash_key=SecretStr("from-vault-xyz")),
    )
    s.assert_safe_for_environment()


def test_get_settings_cached() -> None:
    assert get_settings() is get_settings()
