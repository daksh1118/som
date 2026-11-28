"""Service configuration.

All runtime configuration is read from environment variables (prefix ``SOM_``, nested
sections separated by ``__``), validated by Pydantic, and frozen.

Clinical thresholds that are *configuration* (rather than KB data) are expressed as
:class:`ConfiguredThreshold` so that every threshold carries a ``source_ref`` explaining
where the value came from. No clinical threshold may appear as a bare literal in code.
"""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict

_REPO_ROOT = Path(__file__).resolve().parents[2]
SPEC_REF = "prompt.md (project specification v1)"


class Environment(StrEnum):
    """Deployment environment. ``production`` enables extra safety interlocks."""

    LOCAL = "local"
    TEST = "test"
    STAGING = "staging"
    PRODUCTION = "production"


class ConfiguredThreshold(BaseModel):
    """A numeric threshold that is configuration, with its provenance.

    Attributes:
        value: The numeric value, in ``unit``.
        unit: UCUM unit (or ``1`` for dimensionless counts/ratios, ``d`` for days).
        source_ref: Where this value comes from (spec section, guideline, local policy).
        clinically_reviewed: False until a named clinician has signed the value off.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    value: Decimal
    unit: str
    source_ref: str
    clinically_reviewed: bool = False


def _t(value: str, unit: str, source: str) -> ConfiguredThreshold:
    return ConfiguredThreshold(value=Decimal(value), unit=unit, source_ref=source)


class ClinicalThresholds(BaseModel):
    """Configuration-level thresholds named in the specification.

    Every value is TODO(clinical-review): defaults mirror the specification text and have
    not been signed off by a pharmacist for any deployment.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    creatinine_max_age: ConfiguredThreshold = _t("90", "d", f"{SPEC_REF} §C05")
    dispense_grace_period: ConfiguredThreshold = _t("30", "d", f"{SPEC_REF} §S5")
    normaliser_min_confidence: ConfiguredThreshold = _t("0.85", "1", f"{SPEC_REF} §S4")
    override_suppression_window: ConfiguredThreshold = _t("30", "d", f"{SPEC_REF} §S7 (N days; TODO(clinical-review))")
    acb_flag_score: ConfiguredThreshold = _t("3", "1", f"{SPEC_REF} §C09")
    qt_drug_count_flag: ConfiguredThreshold = _t("2", "1", f"{SPEC_REF} §C10")
    polypharmacy_count: ConfiguredThreshold = _t("5", "1", f"{SPEC_REF} §C14")
    hyperpolypharmacy_count: ConfiguredThreshold = _t("10", "1", f"{SPEC_REF} §C14")
    older_adult_age: ConfiguredThreshold = _t("65", "a", f"{SPEC_REF} §C08")
    very_old_age_modifier: ConfiguredThreshold = _t("80", "a", f"{SPEC_REF} §S7")
    low_egfr_modifier: ConfiguredThreshold = _t("30", "mL/min/{1.73_m2}", f"{SPEC_REF} §S7")
    adult_age: ConfiguredThreshold = _t("18", "a", "TODO(clinical-review): age-group boundary for dose limits")


class DatabaseSettings(BaseModel):
    """PostgreSQL connection settings (KB + app schemas)."""

    model_config = ConfigDict(frozen=True)

    url: SecretStr = SecretStr("postgresql+asyncpg://som:som@localhost:5432/som")
    pool_size: int = Field(default=10, ge=1)
    max_overflow: int = Field(default=10, ge=0)
    statement_timeout_ms: int = Field(default=5_000, ge=100)


class KBSettings(BaseModel):
    """Knowledge-base loading settings."""

    model_config = ConfigDict(frozen=True)

    # "database": load the active release from PostgreSQL (production path).
    # "directory": load a bundle from disk (development / tests only).
    source: str = Field(default="database", pattern="^(database|directory)$")
    bundle_dir: Path = _REPO_ROOT / "knowledge_base" / "fixtures" / "synthetic_v1"
    reload_poll_seconds: float = Field(default=15.0, gt=0)
    allow_synthetic: bool = True


class TelemetrySettings(BaseModel):
    """Logging and tracing settings."""

    model_config = ConfigDict(frozen=True)

    log_level: str = Field(default="INFO", pattern="^(DEBUG|INFO|WARNING|ERROR|CRITICAL)$")
    log_json: bool = True
    otlp_endpoint: str | None = None
    service_name: str = "som-polypharmacy"
    # HMAC key used to pseudonymise patient identifiers in logs/traces/metrics.
    patient_id_hash_key: SecretStr = SecretStr("dev-only-not-secret-change-me")


class AuthSettings(BaseModel):
    """OIDC (Keycloak) settings."""

    model_config = ConfigDict(frozen=True)

    issuer: str = "http://localhost:8080/realms/som"
    audience: str = "som-polypharmacy"
    jwks_url: str = "http://localhost:8080/realms/som/protocol/openid-connect/certs"
    algorithms: tuple[str, ...] = ("RS256", "PS256", "ES256")
    leeway_seconds: int = Field(default=30, ge=0, le=300)


class Settings(BaseSettings):
    """Root settings object. Obtain via :func:`get_settings`."""

    model_config = SettingsConfigDict(
        env_prefix="SOM_",
        env_nested_delimiter="__",
        frozen=True,
        extra="ignore",
    )

    environment: Environment = Environment.LOCAL
    engine_version: str = "0.1.0"
    database: DatabaseSettings = DatabaseSettings()
    kb: KBSettings = KBSettings()
    telemetry: TelemetrySettings = TelemetrySettings()
    auth: AuthSettings = AuthSettings()
    thresholds: ClinicalThresholds = ClinicalThresholds()

    def assert_safe_for_environment(self) -> None:
        """Refuse unsafe combinations (e.g. synthetic KB or default secrets in production).

        Raises:
            ConfigurationError: if the configuration is unsafe for ``environment``.
        """
        from services.common.errors import ConfigurationError  # noqa: PLC0415 (cycle)

        if self.environment is not Environment.PRODUCTION:
            return
        problems: list[str] = []
        if self.kb.allow_synthetic:
            problems.append("kb.allow_synthetic must be false in production")
        if self.kb.source != "database":
            problems.append("kb.source must be 'database' in production")
        if self.telemetry.patient_id_hash_key.get_secret_value().startswith("dev-only"):
            problems.append("telemetry.patient_id_hash_key must be provisioned from Vault/KMS")
        if problems:
            raise ConfigurationError("; ".join(problems))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (cached)."""
    return Settings()
