# Phase 1 report: scaffold, CI, common libs, KB schema, synthetic fixtures, release loader

Date: 2026-11-28

## Built

| Area | Contents |
|---|---|
| Repo scaffold | Spec layout; `pyproject.toml` + `uv.lock` (Python 3.12, exact pins); Ruff, mypy `--strict`, pytest, coverage, Bandit config; pre-commit; `.gitignore` excludes licensed KB data |
| CI | `.github/workflows/ci.yml`: lint (Ruff, mypy, Bandit, KB schema drift, fixture validation) → tests on PostgreSQL 16 with a 90% coverage gate → CycloneDX SBOM, image build, Trivy (HIGH/CRITICAL fails) |
| `services/common` | `config` (env settings, `ConfiguredThreshold` with `source_ref`, production interlocks) · `errors` (typed domain errors, RFC 9457) · `http` (problem+json handlers that never echo input) · `logs` (structlog JSON + PHI filter) · `tracing` (OTel, S1–S10 step spans, PHI-safe attributes) · `auth` (Keycloak JWT/JWKS, RBAC, SMART v2 scopes, ABAC) · `hashing` (canonical JSON, SHA-256, HMAC pseudonyms) · `db` |
| KB domain + schema | Pydantic records for every `kb.*` table; JSON Schema generated and committed; SQLAlchemy models; Alembic `0001` with frozen DDL, `pg_trgm` brand index and immutability triggers |
| Release loader | YAML (safe; floats → Decimal; no timestamp coercion) → JSON Schema → Pydantic → integrity checks → checksum. In-memory index with O(1) lookups. Registry with atomic swap. DB poller for hot reload |
| Release lifecycle | Import as draft; activate (pharmacist ≠ importer + gates; previous active retired); retire; load with checksum re-verification. `som-kb` CLI |
| Adapters | Interface + `merge_contents`. `CriteriaAdapter` (reads YAML). `DDInter2Adapter` and `CommercialKBAdapter` refuse to run until licence and format are confirmed |
| Synthetic KB | `knowledge_base/fixtures/synthetic_v1`: 17 ingredients, 17 products (2 FDCs, 1 suspension in `mg/5.mL`), 8 DDIs (all 4 severities), penicillin → cephalosporin cross-class, renal/hepatic/dose/criteria/crosswalk rows |
| Docs | intended-use, assumptions, ADR-0001…0004, traceability matrix, hazard log seed |

## Test results

Run locally on Windows with Python 3.12.13. Integration tests ran against an embedded
PostgreSQL 16.2 (`pgserver`). That build lacks `pg_trgm`, so the run used
`SOM_TEST_SKIP_TRGM=1`. CI uses `postgres:16.6` with contrib and never sets the flag.

```
ruff check .           All checks passed
mypy . (--strict)      Success: no issues found in 56 source files
bandit                 0 issues
pytest                 186 passed (unit 161 · property 6 · integration 19)
coverage               99.4% lines+branches (gate 90%)
```

Bugs the tests caught and that are now fixed:
* OpenTelemetry's default `record_exception=True` wrote exception **messages** (possible
  PHI) into span status. Spans now record the exception type only.
* An operator-precedence error in the migration-drift filter. The test now compares the
  schema for real.

Not yet verified in an actual GitHub Actions run (no remote configured): the CI workflow
itself and the container build. Docker is not running on this machine.

## Open TODO(clinical-review) items

1. Every `ClinicalThresholds` default (creatinine window 90 d, dispense grace 30 d,
   normaliser confidence 0.85, override suppression window **30 d (spec says "N"; value
   is my placeholder)**, ACB ≥ 3, QT ≥ 2, polypharmacy 5/10, older adult 65, very old 80,
   eGFR < 30 modifier, adult age boundary 18).
2. Age-group model for dose limits (paediatric weight-based dosing not modelled).
3. DDInter 2 severity mapping and licence; CredibleMeds licence.
4. Crosswalk verification policy (are only pharmacist-verified mappings allowed to
   drive interruptive alerts?).
5. UCUM allow-list for strengths.
6. Hazard severity and probability ratings.

## Decisions needed from you

1. **Commercial KB vendor** (FDB / Medi-Span / Lexicomp / Micromedex / DrugBank). It
   determines the adapter and the crosswalk work.
2. **Source of SNOMED CT India Drug Extension / CDCI** access (NRCeS licence) for Snowstorm.
3. **Care-relationship source** for ABAC: FHIR CareTeam, Encounter.participant or the
   HIS duty roster (assumption A15).
4. **Override suppression window N** (S7). A placeholder of 30 days is in config.
5. **Container registry + Indian cloud region** (enables image push and cosign signing in CI).
6. **Self-hosted LLM model choice** for vLLM (needed by Phase 5; affects GPU sizing).
7. Is a **single global active KB release** right, or do hospitals need per-tenant
   overlays (local formulary, local allow-lists) (assumption A3)?

## Next: Phase 2

Normaliser (exact code → brand dictionary → pg_trgm → candidate list; FDC split; UCUM),
and checks C01, C02, C03, C05, C07 as pure functions. Golden suite with ≥ 20 cases per
check, Hypothesis properties (eGFR/CrCl monotonicity, unit round-trips, DDI symmetry,
dose additivity). The golden suite becomes a mandatory activation gate.
