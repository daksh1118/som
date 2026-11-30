# Software requirements specification (IEC 62304 §5.2)

Software: SOM Polypharmacy Safety Agent · Engine 0.5.0 · Status: draft for review.
Software safety classification (IEC 62304): **proposed class B** (a failure could contribute to
a hazardous situation leading to non-serious injury because a qualified clinician reviews every
output and the software never acts on orders). TODO(clinical-review / regulatory-review): confirm;
the risk file (`docs/risk/hazard-log.md`) is the input.

Each requirement cites its source in the specification (`prompt.md`) and its verification.
`docs/traceability.md` lists design and code per requirement.

## 1. Intended use and users

See `docs/intended-use.md` and `docs/usability/alert-ui.md` (use specification).

## 2. Functional requirements

| ID | Requirement | Source | Verification |
|---|---|---|---|
| SRS-F01 | Accept draft orders (structured, or free text converted to drafts that need explicit confirmation) and a patient reference; return a check result | API, S1–S2 | `unit/test_api`, `test_api_llm`, web `PrescriptionPanel.test` |
| SRS-F02 | Fetch patient context (meds, dispenses, statements, allergies, conditions, labs) from FHIR within a time budget, with per-source availability | S3 | `unit/test_context`, chaos |
| SRS-F03 | Normalise products to ingredients (brands, FDCs, UCUM); never auto-accept ambiguous matches; report unresolved medicines | S4 | `unit/test_normaliser`, golden C01/C03 |
| SRS-F04 | Expand SNOMED condition codes to their ancestors via the terminology service; use cached maps when it is down; report exact-only matching | S4, degradation | `unit/test_terminology`, golden C04-022..024, chaos |
| SRS-F05 | Reconcile medicines into evidence labels (confirmed/likely active, historical, unknown, draft) | S5 | `unit/test_context`, `property/test_reconciliation_properties` |
| SRS-F06 | Evaluate checks C01–C14 deterministically from KB data and configuration; every check reports PERFORMED / PARTIAL / NOT_PERFORMED with reasons | S6 | golden suite (≥ 20 cases per check), `unit/test_engine`, `test_phase6` |
| SRS-F07 | Prioritise findings into tiers; suppress repeats after an override within the configured window | S7 | `unit/test_prioritise` |
| SRS-F08 | Explanations by the LLM only after verification against the finding; template fallback; streamed; never on the synchronous path | S8 | `unit/test_llm_gateway`, `llm_eval/test_hallucination` |
| SRS-F09 | Clinician actions (accept, override with coded reason, modify) recorded with idempotency | S10 | `unit/test_api`, `integration/test_phase4_pg`, e2e override |
| SRS-F10 | CDS Hooks 2.0 services (order-select, order-sign) with prefetch | API | `contract/test_cds_hooks` |
| SRS-F11 | SMART on FHIR v2 app: EHR launch with PKCE S256, prescription panel, alert detail, override, timeline, KB manager, analytics | Frontend | web unit tests, `web/e2e/smart-launch.spec.ts` |
| SRS-F12 | KB releases immutable; activation needs a pharmacist other than the importer and a passing golden suite | KB | `integration/test_kb_repository_pg`, `test_cli_pg` |
| SRS-F13 | Background rechecks on FHIR events; notify on new or worsened findings | Event worker | `unit/test_worker` |
| SRS-F14 | Override analytics per rule and department | API | `integration/test_phase4_pg` |
| SRS-F15 | Validation-study support: de-identified export of check runs + findings for a dual-clinician reference review, and scoring (sensitivity, PPV, false alerts per patient, missed major problems, review time, inter-reviewer kappa) | Quality §validation | `unit/test_validation_study` (canary leak test), `integration/test_app_pg::test_validation_study_export_from_database` |

## 3. Safety requirements

| ID | Requirement | Source | Verification |
|---|---|---|---|
| SRS-S01 | Never state "no problems" unless all 14 checks were PERFORMED and there are no findings | Acceptance criteria | `test_engine::test_never_claims_no_problems_*`, `property`, web `coverage.test`, e2e, k6 `som_incomplete_claimed_safe` |
| SRS-S02 | Never block prescribing, including when the service is unavailable | Intended use | API design (advisory cards only); chaos (every row answers) |
| SRS-S03 | Degrade visibly per the degradation matrix (FHIR, terminology, LLM, Redis, DB, KB) | Performance §degradation | `chaos/test_killed_services`, `chaos/test_degradation_matrix` |
| SRS-S04 | Every finding reproducible from (input_hash, engine_version, kb_release_id) | Acceptance criteria | `integration/test_app_pg::test_rows_audit_and_outbox`, golden determinism |
| SRS-S05 | Verifier blocks 100 % of seeded hallucinations | Acceptance criteria | `llm_eval/test_hallucination` |
| SRS-S06 | Synthetic KB never used clinically (production interlocks; banner) | KB policy | `test_config::test_production_interlocks_*`, Helm smoke test, alert `SomSyntheticKBInProduction` |

## 4. Performance requirements

| ID | Requirement | Verification |
|---|---|---|
| SRS-P01 | Synchronous check p95 ≤ 300 ms, p99 ≤ 600 ms at 200 req/s per pod (LLM excluded) | k6 (`tests/load/check_load.js`): CI at reduced rate; authoritative staging Job `tests/load/k8s-job.yaml`. **Not yet demonstrated** (see `docs/performance/load-test-report.md`) |
| SRS-P02 | Rule evaluation ≤ 20 ms for 30 medicines | `unit/test_performance` (perf marker) |
| SRS-P03 | LLM explanation p95 ≤ 3 s, streamed | metric `som_explanation_duration_seconds` + alert; model not yet chosen |
| SRS-P04 | Background recheck ≤ 10 s after the event | metric `som_recheck_lag_seconds` + alert; Kafka hosting not yet chosen |
| SRS-P05 | Availability 99.9 %; stateless, horizontally scalable pods | HPA/PDB/blue-green (Helm); burn-rate alert |

## 5. Security and privacy requirements

| ID | Requirement | Verification |
|---|---|---|
| SRS-SEC01 | OAuth2/OIDC + SMART v2; RBAC + ABAC (tenant, facility, care relationship) | `unit/test_auth`, `integration/test_phase7_pg`, e2e |
| SRS-SEC02 | Tenant isolation by PostgreSQL RLS as a second boundary | `integration/test_app_pg::test_rls_*` |
| SRS-SEC03 | No PHI in logs, traces, metrics or error responses | `unit/test_logs`, `test_tracing`, `test_metrics`, `contract/test_openapi_fuzz::test_error_bodies_do_not_reflect_input` |
| SRS-SEC04 | Tamper-evident audit (hash chains) for checks, reads and actions | `integration/test_app_pg::test_tampering_breaks_chain`, `::test_sharded_chains_verify_and_detect_tampering` |
| SRS-SEC05 | TLS 1.3 in transit; AES-256 (KMS) at rest; secrets only from the secret store | Terraform, Helm (ExternalSecret), Trivy config scan |
| SRS-SEC06 | No PHI to third-party LLMs (self-hosted only) | `LLMSettings` (in-cluster base URL), NetworkPolicy egress allow-list |
| SRS-SEC07 | Data residency in India | Terraform region validation |

## 6. Interfaces

OpenAPI 3.1 (`web/openapi.json`, fuzzed by Schemathesis); CDS Hooks 2.0; FHIR R4 (read, plus
DetectedIssue / AuditEvent / Provenance out); SMART App Launch v2; Prometheus, OTLP.

## 7. Open items

TODO(clinical-review): clinical content of every check, golden case sign-off, tier wording.
TODO(regulatory-review): CDSCO class (`docs/regulatory/cdsco-classification.md`), IEC 62304
class confirmation.
