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
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, SecretStr, model_validator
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
    """Thresholds used *outside* the rule engine (input preparation, alert handling).

    Thresholds that change a check result live in the versioned, checksummed check
    policy (``knowledge_base/rules/check_policy.yaml``) instead, so that every result stays
    reproducible. Every value here is TODO(clinical-review).
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    dispense_grace_period: ConfiguredThreshold = _t("30", "d", f"{SPEC_REF} §S5")
    normaliser_min_confidence: ConfiguredThreshold = _t("0.85", "1", f"{SPEC_REF} §S4")
    normaliser_ambiguity_margin: ConfiguredThreshold = _t(
        "0.05", "1", "ADR-0005: runner-up within margin forces clinician selection; TODO(clinical-review)")


class DatabaseSettings(BaseModel):
    """PostgreSQL connection settings (KB + app schemas)."""

    model_config = ConfigDict(frozen=True)

    url: SecretStr = SecretStr("postgresql+asyncpg://som:som@localhost:5432/som")
    #: Per worker *process*. Sizing rule: pods × workers × (pool_size + max_overflow) must stay below
    #: the server's max_connections minus reserved slots (or go through PgBouncer). See the Helm values.
    pool_size: int = Field(default=5, ge=1)
    max_overflow: int = Field(default=5, ge=0)
    statement_timeout_ms: int = Field(default=5_000, ge=100)
    #: TCP connect timeout. A partitioned DB must not stall a check for asyncpg's 60 s default.
    connect_timeout_s: float = Field(default=1.0, gt=0)
    #: Max wait for a pooled connection before giving up.
    pool_timeout_s: float = Field(default=1.0, gt=0)
    #: After a DB failure on the check path, skip DB calls for this long (then one trial call).
    breaker_reset_s: float = Field(default=5.0, gt=0)
    #: Behind PgBouncer in transaction mode: disable asyncpg's prepared-statement caches (they are
    #: per server connection, which transaction pooling does not pin). RLS uses SET LOCAL, which is safe.
    pgbouncer: bool = False
    #: Independent audit hash chains per tenant (appends to one chain are serialised).
    audit_chain_shards: int = Field(default=16, ge=1, le=1024)
    #: Separate login for KB import/activation (member of som_kb_admin). Unset → KB admin API disabled.
    kb_admin_url: SecretStr | None = None


class KBSettings(BaseModel):
    """Knowledge-base loading settings."""

    model_config = ConfigDict(frozen=True)

    #: Golden suite run as a mandatory activation gate (deployment provides the suite for its KB source).
    golden_suite_dir: Path = _REPO_ROOT / "tests" / "golden"
    golden_min_cases_per_check: int = Field(default=20, ge=1)

    # "database": load the active release from PostgreSQL (production path).
    # "directory": load a bundle from disk (development / tests only).
    source: str = Field(default="database", pattern="^(database|directory)$")
    bundle_dir: Path = _REPO_ROOT / "knowledge_base" / "fixtures" / "synthetic_v1"
    reload_poll_seconds: float = Field(default=15.0, gt=0)
    allow_synthetic: bool = True


#: SMART v2 system scopes for what the service reads (patient context, care team) and writes (outbox).
DEFAULT_SMART_SCOPE: Final = " ".join((
    *(f"system/{t}.rs" for t in ("Patient", "MedicationRequest", "MedicationDispense", "MedicationStatement",
                                  "Observation", "Condition", "AllergyIntolerance", "CareTeam")),
    *(f"system/{t}.c" for t in ("DetectedIssue", "Provenance", "AuditEvent")),
))


class SMARTBackendSettings(BaseModel):
    """SMART Backend Services sign-in for the FHIR server (``services/context/smart_auth.py``).

    Off while ``client_id`` is unset. The service signs a short JWT with its private key, exchanges it
    at the hospital's token endpoint for a short-lived access token, and renews it before it expires.
    The hospital registers the matching public key (``som-smart jwks``).
    """

    model_config = ConfigDict(frozen=True)

    client_id: str | None = None
    #: Unset: discovered from ``[fhir base]/.well-known/smart-configuration``.
    token_url: str | None = None
    #: "private_key_jwt" is the SMART standard. "client_secret" (HTTP Basic) is for development
    #: identity servers only and is refused in production.
    auth_method: str = Field(default="private_key_jwt", pattern="^(private_key_jwt|client_secret)$")
    #: PEM private key: a mounted secret file, or the PEM itself (exactly one).
    private_key_file: Path | None = None
    private_key: SecretStr | None = None
    #: ``kid`` of the registered public key.
    key_id: str | None = None
    algorithm: str = Field(default="RS384", pattern="^(RS384|ES384)$")
    client_secret: SecretStr | None = None
    #: TODO(decision): confirm with each hospital's FHIR server (SMART v1 servers use ``system/*.read``).
    scope: str = DEFAULT_SMART_SCOPE
    #: Renew the access token this long before it expires.
    refresh_margin_s: float = Field(default=60.0, ge=0)
    timeout_s: float = Field(default=2.0, gt=0)

    @model_validator(mode="after")
    def _complete(self) -> SMARTBackendSettings:
        if self.client_id is None:
            return self
        if self.auth_method == "private_key_jwt":
            if (self.private_key_file is None) == (self.private_key is None):
                raise ValueError("fhir.smart needs exactly one of private_key_file or private_key")
            if not self.key_id:
                raise ValueError("fhir.smart.key_id is required (the kid of the registered public key)")
        elif self.client_secret is None:
            raise ValueError("fhir.smart.client_secret is required for auth_method client_secret")
        return self


class FHIRSettings(BaseModel):
    """FHIR R4 server (HAPI) access for patient context (S3)."""

    model_config = ConfigDict(frozen=True)

    base_url: str = "http://localhost:8090/fhir"
    #: Fixed bearer token (development, or a server that issues long-lived tokens). Prefer ``smart``.
    bearer_token: SecretStr | None = None
    #: SMART Backend Services sign-in (client credentials). Can't be combined with ``bearer_token``.
    smart: SMARTBackendSettings = SMARTBackendSettings()
    request_timeout_s: float = Field(default=1.0, gt=0)
    #: Whole-of-S3 budget; past it the check degrades to "patient history unavailable".
    context_budget_s: float = Field(default=1.5, gt=0)
    max_pages: int = Field(default=10, ge=1)
    page_size: int = Field(default=100, ge=1, le=1000)
    #: How far back MedicationRequest/Dispense/Statement and labs are fetched (days).
    history_lookback_days: int = Field(default=365, ge=1)
    #: Fetch the patient and all first search pages in one FHIR ``batch`` request (1 round trip
    #: instead of ~8). Falls back to individual requests if the server rejects batches.
    batch: bool = False

    @model_validator(mode="after")
    def _one_credential(self) -> FHIRSettings:
        if self.bearer_token is not None and self.smart.client_id is not None:
            raise ValueError("set either fhir.bearer_token or fhir.smart, not both")
        return self


class RedisSettings(BaseModel):
    """Redis: patient-context cache and idempotency store."""

    model_config = ConfigDict(frozen=True)

    url: SecretStr = SecretStr("redis://localhost:6379/0")
    context_ttl_s: int = Field(default=300, ge=1)
    idempotency_ttl_s: int = Field(default=86_400, ge=60)
    #: Connect / per-command timeouts. The cache is optional on the check path: a slow or
    #: partitioned Redis must cost milliseconds, not the client's unbounded default.
    connect_timeout_s: float = Field(default=0.2, gt=0)
    op_timeout_s: float = Field(default=0.2, gt=0)
    #: After a Redis failure, bypass the cache for this long (then one trial command).
    breaker_reset_s: float = Field(default=5.0, gt=0)


class AccessSettings(BaseModel):
    """How the care relationship for ABAC is resolved (assumption A15; decision pending)."""

    model_config = ConfigDict(frozen=True)

    #: "fhir_careteam": user must be an active participant of an active CareTeam for the patient.
    #: "facility": facility match only (development/test; refused in production).
    care_relationship: str = Field(default="fhir_careteam", pattern="^(fhir_careteam|facility)$")


class CDSClient(BaseModel):
    """A trusted CDS Hooks client (EHR). Its JWTs are verified against ``jwks_url``."""

    model_config = ConfigDict(frozen=True)

    tenant_id: str
    jwks_url: str


class CDSSettings(BaseModel):
    """CDS Hooks 2.0 service settings."""

    model_config = ConfigDict(frozen=True)

    #: issuer (``iss``) → client. Set via SOM_CDS__CLIENTS='{"https://ehr.example": {...}}'.
    clients: dict[str, CDSClient] = Field(default_factory=dict)
    #: Expected JWT audience: this service's discovery URL.
    audience: str = "http://localhost:8000/cds-services"
    #: SMART app URL for "open alert detail" links on cards.
    app_url: str = "http://localhost:5173/launch"


class LLMSettings(BaseModel):
    """Self-hosted LLM (vLLM, OpenAI-compatible API). No PHI ever leaves hospital infrastructure."""

    model_config = ConfigDict(frozen=True)

    #: e.g. http://vllm.som.internal:8000 ; None disables the LLM (rule-based / template fallbacks).
    base_url: str | None = None
    model: str = "TODO(decision): self-hosted open-weight instruct model"
    api_key: SecretStr | None = None
    #: "response_format" (OpenAI json_schema) or "guided_json" (vLLM extra parameter).
    guided_decoding: str = Field(default="response_format", pattern="^(response_format|guided_json)$")
    explanation_timeout_s: float = Field(default=3.0, gt=0)
    extraction_timeout_s: float = Field(default=5.0, gt=0)
    ranking_timeout_s: float = Field(default=1.5, gt=0)
    max_input_chars: int = Field(default=2000, ge=100, le=20_000)


class ASRSettings(BaseModel):
    """Optional self-hosted speech-to-text for doctor dictation (OpenAI-compatible
    ``/v1/audio/transcriptions``, e.g. a Whisper-class model served in the hospital network).

    ``base_url`` None disables dictation: the endpoint answers 503 and the doctor types instead.
    Audio and transcripts are PHI: never stored, logged or sent outside hospital infrastructure.
    """

    model_config = ConfigDict(frozen=True)

    base_url: str | None = None
    model: str = "TODO(decision): self-hosted Whisper-class speech model"
    api_key: SecretStr | None = None
    timeout_s: float = Field(default=15.0, gt=0)
    #: Upper bound on one upload (about 2–3 minutes of compressed speech).
    max_audio_bytes: int = Field(default=5_000_000, ge=10_000, le=50_000_000)
    #: Prompt hint for the recogniser (drug names, Indian prescription shorthand). Not PHI.
    vocabulary_hint: str = "Tab Cap Syp Inj OD BD TDS HS SOS 1-0-1 mg mcg ml"


class RiskModelSettings(BaseModel):
    """Hospital-trained patient risk model, scored in **shadow mode** only (never shown; ADR-0016).

    ``path`` None disables it. A model trained on synthetic data loads only if ``allow_synthetic``.
    """

    model_config = ConfigDict(frozen=True)

    path: Path | None = None
    allow_synthetic: bool = False


class TerminologySettings(BaseModel):
    """FHIR terminology server (e.g. Snowstorm with SNOMED CT + India extension) for SNOMED subsumption.

    ``base_url`` None → no subsumption: SNOMED condition codes match KB rules exactly.
    """

    model_config = ConfigDict(frozen=True)

    base_url: str | None = None
    #: SNOMED CT edition/version URI passed as ``system-version`` (None → server default).
    snomed_version: str | None = None
    bearer_token: SecretStr | None = None
    #: Whole-of-step budget for expanding all of one patient's condition codes.
    budget_s: float = Field(default=0.5, gt=0)
    #: Cached ancestor sets younger than this are used without calling the server.
    refresh_s: int = Field(default=86_400, ge=1)
    #: How long a cached map may still be used while the server is down ("cached maps + warning").
    cache_ttl_s: int = Field(default=30 * 86_400, ge=3600)
    max_codes: int = Field(default=200, ge=1, le=2000)


class RetentionSettings(BaseModel):
    """Retention periods for the purge job (``services/ops/retention.py``).

    TODO(legal-review): every period is unset by default, which means "keep". The hospital's legal
    and records team sets them (``docs/compliance/data-retention.md``).
    """

    model_config = ConfigDict(frozen=True)

    #: Login in the ``som_retention`` role (the only role the append-only triggers let delete).
    database_url: SecretStr | None = None
    #: Check runs (with findings, clinician actions, outbox and idempotency rows) older than this.
    check_runs_days: int | None = Field(default=None, ge=1)
    #: FHIR outbox rows delivered more than this many days ago.
    outbox_delivered_days: int | None = Field(default=None, ge=1)
    #: Durable idempotency records older than this.
    idempotency_days: int | None = Field(default=None, ge=1)
    batch_size: int = Field(default=500, ge=1, le=10_000)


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
    database: DatabaseSettings = DatabaseSettings()
    kb: KBSettings = KBSettings()
    telemetry: TelemetrySettings = TelemetrySettings()
    auth: AuthSettings = AuthSettings()
    fhir: FHIRSettings = FHIRSettings()
    redis: RedisSettings = RedisSettings()
    access: AccessSettings = AccessSettings()
    cds: CDSSettings = CDSSettings()
    llm: LLMSettings = LLMSettings()
    asr: ASRSettings = ASRSettings()
    risk_model: RiskModelSettings = RiskModelSettings()
    terminology: TerminologySettings = TerminologySettings()
    retention: RetentionSettings = RetentionSettings()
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
        if self.access.care_relationship != "fhir_careteam":
            problems.append("access.care_relationship must be 'fhir_careteam' in production")
        if self.risk_model.allow_synthetic:
            problems.append("risk_model.allow_synthetic must be false in production")
        if self.asr.base_url and self.asr.model.startswith("TODO"):
            problems.append("asr.model must name the approved speech model when dictation is enabled")
        smart = self.fhir.smart
        if smart.client_id is not None and smart.auth_method != "private_key_jwt":
            problems.append("fhir.smart.auth_method must be private_key_jwt in production")
        if smart.token_url is not None and not smart.token_url.startswith("https://"):
            problems.append("fhir.smart.token_url must use https in production")
        if problems:
            raise ConfigurationError("; ".join(problems))


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the process-wide settings (cached)."""
    return Settings()
