# IEC 62304 traceability matrix (living document)

Requirement ids: `SPEC-*` cite sections of the specification (`prompt.md`). The SRS
(`docs/srs.md`, Phase 8) assigns formal `SRS-*` ids, each with its source section and
verification; the rows below give the design and code for the same requirements.

| Requirement | Design | Code | Tests |
|---|---|---|---|
| SPEC-P4 Reproducible: KB release identity on every result | ADR-0003 | `knowledge_base/bundle.py`, `memory.ReleaseInfo` | `test_kb_bundle::test_checksum_*`, `property/test_kb_properties::test_checksum_invariant_under_row_permutation`, `integration/test_kb_repository_pg::test_import_roundtrip_preserves_checksum` |
| SPEC-P4 KB releases immutable | ADR-0003 | `migrations/versions/0001_kb_schema.py` | `integration/test_kb_repository_pg::test_triggers_block_mutation_of_active_release`, `::test_content_update_blocked_even_for_drafts`, `::test_single_active_release_enforced_by_index` |
| SPEC-KB Pharmacist approval to activate | assumptions A4 | `repository.activate` | `integration/test_kb_repository_pg::test_activation_rules`, `integration/test_cli_pg` |
| SPEC-KB Golden suite gate before activation | assumptions A5 | `repository.ActivationGate` | `::test_activation_rules` (gate failure keeps the release draft); the golden gate itself arrives in Phase 2 |
| SPEC-KB Hot-reload on activation | assumptions A12, A13 | `registry.ReleaseWatcher` | `test_kb_registry::test_watcher_*`, `integration::test_watcher_hot_reloads_from_database` |
| SPEC-KB O(1) lookups by ingredient / sorted pair | — | `memory.InMemoryKB` | `test_kb_memory`, `property::test_interaction_lookup_symmetric_over_all_ingredient_pairs` |
| SPEC-KB YAML rules validated by JSON Schema | ADR-0003 §4 | `loader.py`, `schemas.py` | `test_kb_loader`, `test_kb_schema` |
| SPEC-KB Synthetic fixtures labelled, not for clinical use | ADR-0004 | `bundle.integrity_problems`, `config.assert_safe_for_environment`, `registry.swap` | `test_kb_bundle::test_synthetic_release_cannot_cite_real_sources`, `test_config::test_production_interlocks_*`, `test_kb_registry::test_synthetic_refused_when_disallowed`, `integration::test_synthetic_activation_blocked_when_disallowed` |
| SPEC-P3 Fail visibly: KB not loaded → unavailable, never "no problems" | — | `errors.KBNotLoadedError`, `registry.current` | `test_kb_registry::test_empty_registry_raises_not_loaded`, `test_errors_http::test_kb_not_loaded_is_503_problem` |
| SPEC-CS No PHI in logs / traces / errors | — | `logs.PHIFilter`, `tracing.safe_attributes`, `tracing.step_span`, `http._validation_handler` | `test_logs`, `test_tracing::test_step_span_error_records_type_only`, `test_errors_http::test_unhandled_error_leaks_nothing`, `::test_validation_error_omits_input_values` |
| SPEC-CS RFC 9457 problem+json | — | `errors.py`, `http.py` | `test_errors_http` |
| SPEC-CS Thresholds are config/KB data with source_ref | — | `config.ClinicalThresholds` | `test_config::test_every_threshold_has_provenance_and_is_unreviewed_by_default` |
| SPEC-SEC RBAC + ABAC (role, facility, care relationship), SMART scopes | assumptions A14, A15 | `auth.py` | `test_auth` |
| SPEC-OBS Tracing across S1–S10 | — | `tracing.WorkflowStep`, `step_span` | `test_tracing` |

## Phase 2: normaliser and rule engine

| Requirement | Design | Code | Tests |
|---|---|---|---|
| SPEC-S4 Resolution order code → brand → trigram → clinician selection | ADR-0005 | `services/normalizer/normaliser.py` | `unit/test_normaliser.py`, golden `C01-020/021`, `C02-021`, `C03-022` |
| SPEC-S4 FDC decomposition, strengths in UCUM base units | ADR-0005 §5 | `normaliser._product_result`, `normalizer/units.py` | `test_normaliser::test_exact_brand`, `::test_suspension_strength_in_base_units`, `test_units`, `property/test_engine_properties::test_*round_trip*` |
| SPEC-STACK pg_trgm brand fuzzy search | ADR-0005 §2 | `normalizer/trigram.py`, `normalizer/pg_search.py` | `test_normaliser::test_trigrams_match_pg_trgm_definition`, `integration/test_pg_trgm_parity` |
| SPEC-C01 Same-ingredient (incl. FDC) and ATC-4 duplication, allow-list | — | `checks/c01_duplication.py`, policy `duplication` | golden `C01-001…024`, `test_engine::test_allowed_*` |
| SPEC-C02 Pairwise ingredient-level DDI with severity, mechanism, management, evidence, source | — | `checks/c02_interactions.py` | golden `C02-001…022`, `property::test_ddi_symmetric_under_permutation`, `test_engine::test_intra_product_pairs_opt_in` |
| SPEC-C03 Direct + class + cross-sensitivity (warning), verification/criticality | — | `checks/c03_allergy.py` | golden `C03-001…023` |
| SPEC-C05 CG CrCl, CKD-EPI 2021, creatinine window, NOT_PERFORMED when missing/stale, UCUM µmol/L | ADR-0006 | `rule_engine/renal_function.py`, `checks/c05_renal.py` | `unit/test_renal_function` (hand values + float oracle), `property::test_egfr_*`, `::test_crcl_monotone`, golden `C05-001…024` |
| SPEC-C07 Per-dose / per-day limits by route and age group; cumulative same-ingredient total | — | `checks/c07_dose.py` | golden `C07-001…026`, `property::test_cumulative_paracetamol_is_additive` |
| SPEC-S6 Checks are pure functions returning status, findings, reasons | — | `rule_engine/engine.py`, `checks/base.py` | `test_engine::test_every_catalogue_check_reported_in_order`, `::test_check_exception_is_contained` |
| SPEC-P3 / AC-2 Never "no issues" when a check was NOT_PERFORMED | — | `EngineResult.may_state_no_problems` | `test_engine::test_never_claims_no_problems_*`, `property::test_never_silent_when_incomplete` |
| SPEC-P4 / AC-3 Reproducible from input hash + engine/policy version + KB release | ADR-0006 | `engine.input_hash`, `EngineResult` stamp | `test_engine::test_reproducibility_stamp_and_determinism`, `test_policy_checksum_stable_and_sensitive` |
| SPEC-KB Golden suite must pass before activation | — | `rule_engine/golden.GoldenSuiteGate`, `knowledge_base/cli.py activate` | `golden/test_golden::test_gate_*`, `integration/test_cli_pg::test_cli_activation_*` |
| SPEC-PERF Rule evaluation ≤ 20 ms for 30 medicines | — | `engine.py` | `unit/test_performance` (CI step "Latency budgets") |
| SPEC-QA Coverage ≥ 90 % lines / ≥ 85 % branches (rule engine, normaliser) | — | `scripts/coverage_gate.py` | CI step "Per-package coverage gate" |

## Phase 3: context, reconciliation, /v1/checks, persistence, audit

| Requirement | Design | Code | Tests |
|---|---|---|---|
| SPEC-S3 FHIR R4 context fetch (Patient, MedicationRequest/Dispense/Statement, AllergyIntolerance, Condition, Observation) | — | `context/fhir_client.py`, `context/service.py`, `context/mapping.py` | `unit/test_context.py` (client, mapping, service) |
| SPEC-S3 Redis cache with event invalidation | ADR-0009 | `context/cache.py`, `ContextService.invalidate` | `test_context::test_cache_hit_and_invalidate`, `::test_redis_cache_with_fakeredis` |
| SPEC-S5 Labels CONFIRMED/LIKELY/HISTORICAL/UNKNOWN with evidence | ADR-0007 | `context/reconciliation.py` | `test_context::test_classify`, `::test_label_rules`, `property/test_reconciliation_properties` |
| SPEC-API POST /v1/checks, GET /v1/checks/{id} incl. NOT_PERFORMED reasons | — | `agent_api/app.py`, `agent_api/workflow.py` | `unit/test_api.py`, `integration/test_app_pg.py` |
| SPEC-API Idempotency key on POSTs | ADR-0009 | `workflow._replay`, `app.idempotency` | `integration::test_persist_get_replay_conflict` |
| SPEC-API RFC 9457 errors | — | `common/http.py` | `test_api::test_kb_not_loaded_is_503`, `::test_validation_and_auth_errors` |
| SPEC-WF Explicit state machine with per-step traces | — | `workflow.CheckWorkflow` | `test_api::test_check_with_history` (workflow steps) |
| SPEC-P4 Store input hash/snapshot, engine, KB release, time, user; exact re-creation | ADR-0009 | `persistence.save_check_run` | `integration::test_rows_audit_and_outbox` (re-run reproduces hash + ids) |
| SPEC-S9 DetectedIssue per finding + AuditEvent + Provenance | ADR-0009 | `agent_api/fhir_out.py` | `contract/test_fhir_resources.py`, `integration::test_rows_audit_and_outbox`, `::test_outbox_failure_is_retried_later` |
| SPEC-SEC Append-only, hash-chained audit table | ADR-0009 | `agent_api/audit.py`, migration 0002 | `integration::test_tampering_breaks_chain`, `::test_append_only_and_finding_guard` |
| SPEC-SEC Multi-tenancy with RLS | ADR-0008 | migration 0002 | `integration::test_rls_isolates_tenants`, `::test_rls_write_check` |
| SPEC-SEC RBAC + ABAC (role, facility, care relationship) | ADR-0008 | `context/access.py`, `workflow._context` | `test_api::test_no_care_relationship_is_403`, `::test_system_role_skips_care_team`, `::test_non_clinical_roles_cannot_run_checks`, `integration::test_reader_needs_care_relationship` |
| SPEC-DEG FHIR down → drafts only + banner; KB not loaded → 503; DB down → result returned | — | `workflow.py` | `chaos/test_degradation_matrix.py` |
| SPEC-HEALTH ready = KB + FHIR + DB | — | `app.ready` | `test_api::test_health`, `test_app_lifespan` |

## Phase 4: CDS Hooks, prioritisation, clinician actions, analytics

| Requirement | Design | Code | Tests |
|---|---|---|---|
| SPEC-S7 final severity = f(base, eGFR < 30, age ≥ 80, evidence labels) | ADR-0010 | `rule_engine/prioritise.py`, policy `prioritisation` | `unit/test_prioritise.py` (`test_age_modifier_*`, `test_egfr_modifier_*`, property test) |
| SPEC-S7 tiers INTERRUPTIVE / PASSIVE / INFO | ADR-0010 | `prioritise._tier` | `test_prioritise::test_tier_rules`, `::test_policy_switches` |
| SPEC-S7 de-duplication of overlapping findings | ADR-0010 | `prioritise` groups | `test_prioritise::test_groups_overlapping_findings_one_primary` |
| SPEC-S7 suppression of same-clinician overrides within N days, kept in audit | ADR-0010 | `persistence.recent_override_keys`, `workflow._override_keys` | `test_prioritise::test_suppression_*`, `integration/test_phase4_pg::test_actions_validation_replay_and_suppression` |
| SPEC-P7 only high-severity patient-relevant alerts interrupt | ADR-0010 | `cds_hooks.cards_for` | `contract/test_cds_hooks::test_order_sign_with_full_prefetch`, `::test_order_select_focuses_on_selection` |
| SPEC-API CDS Hooks discovery, order-select, order-sign, prefetch | — | `agent_api/cds_hooks.py` | `contract/test_cds_hooks.py` |
| SPEC-CARD summary, severity, tier, medicines + evidence labels, rule id, KB version, source, suggested actions, override reasons | ADR-0010 | `cds_hooks._finding_card` | `test_cds_hooks::assert_card_contract`, `::test_order_sign_with_full_prefetch` |
| SPEC-P3 never block prescribing; never silent | ADR-0010 | `cds_hooks._run`, `unavailable_card` | `test_cds_hooks::test_kb_not_loaded_returns_unavailable_card_not_error` |
| SPEC-S10 ACCEPT / OVERRIDE (coded + free text) / MODIFY_ORDER | ADR-0010 | `routes_admin.act`, `persistence.record_action`, CDS feedback | `test_phase4_pg::test_actions_*`, `::test_cds_feedback_stored_as_action` |
| SPEC-API GET /v1/analytics/overrides per rule, per department | — | `persistence.override_analytics` | `test_phase4_pg::test_override_analytics` |
| SPEC-API POST /v1/kb/releases, /activate (pharmacist approval) | ADR-0011 | `routes_admin` KB routes | `test_phase4_pg::test_kb_admin_api`, `::test_app_role_cannot_write_kb` |
| SPEC-S1 events → background recheck, notify only new/worsened; idempotent consumers | ADR-0011 | `event_worker/worker.py` | `unit/test_worker.py` |

## Phase 5: LLM gateway

| Requirement | Design | Code | Tests |
|---|---|---|---|
| SPEC-P2 LLM limited to extract / rank / explain; JSON-schema output; verifier | ADR-0012 | `llm_gateway/gateway.py`, `client.py`, `models.py` | `unit/test_llm_gateway.py` |
| SPEC-P2 verifier rejects any drug, dose, claim or source not in the input | ADR-0012 | `llm_gateway/verifier.py` | `llm_eval/test_hallucination.py` (258/258 explanation, 1383/1383 extraction), `integration/test_explanations_pg.py` |
| AC-5 verifier blocks 100 % of seeded hallucinations | ADR-0012 | `verifier.py` | `test_hallucination::test_every_injected_*` |
| SPEC-S2 free text → draft MedicationRequest, doctor confirms | ADR-0012 | `gateway.extract_orders`, `POST /v1/extract/medication-orders` | `test_llm_gateway::test_llm_extraction_*`, `unit/test_api_llm.py` |
| SPEC-S4.4 LLM picks one KB candidate or none | ADR-0005, ADR-0012 | `gateway.rank` | `test_llm_gateway::test_ranking_reorders_but_never_resolves`, `test_api_llm::test_normalize_with_rank` |
| SPEC-S8 async explanations, temperature 0, 3 s timeout, template fallback, SSE | ADR-0012 | `gateway.explain`, `templates.py`, `GET /v1/checks/{id}/explanations` | `test_llm_gateway::test_explanation_*`, `integration/test_explanations_pg.py` |
| SPEC-P8 free text is data; prompt-injection defence | ADR-0012 | `llm_gateway/sanitize.py`, `prompts.py` | `test_llm_gateway::test_sanitize_and_fence`, `::test_prompts_fence_data_and_state_rule`, `::test_extraction_without_llm_and_warnings` |
| SPEC-P5 no PHI to third parties; PHI-safe logging | ADR-0012 | self-hosted client; explanation input excludes identifiers; client logs sizes only | `test_llm_gateway::test_explanation_prompt_contains_no_identifiers` |
| SPEC-QA LLM eval set ≥ 200 (EN/Hinglish), field-level P/R | ADR-0012 | `llm_gateway/evaluation.py`, `tests/llm_eval/` | `llm_eval/test_llm_eval.py` (report in `reports/`) |
| SPEC-DEG LLM down → template explanations (and rule-based extraction) | ADR-0012 | `gateway.py` | `test_llm_gateway::test_extraction_falls_back_to_rule_parser`, `::test_explanation_accepted_rejected_and_fallbacks` |

## Phase 6: remaining checks

| Requirement | Design | Code | Tests |
|---|---|---|---|
| SPEC-C04 drug–disease via FHIR Condition (ICD-10/SNOMED) | ADR-0013 | `checks/c04_drug_disease.py` | golden `C04-001…021` |
| SPEC-C06 Child-Pugh; missing components → partial, flagged incomplete | ADR-0013 | `checks/c06_hepatic.py`, policy `hepatic` | golden `C06-001…021`, `unit/test_phase6::test_child_pugh_*` |
| SPEC-C08 Beers 2023 / STOPP-START v3 as data rules with citation ids | ADR-0013 | `knowledge_base/criteria.py`, `checks/c08_older_adult.py` | golden `C08-001…021`, `test_phase6::test_logic_validation_*`, `::test_bundle_rejects_bad_criteria` |
| SPEC-C09 cumulative ACB, flag ≥ 3 (configurable) | ADR-0013 | `checks/c09_c10_burden.evaluate_acb`, policy `acb` | golden `C09-001…020` |
| SPEC-C10 QT burden: ≥ 2 known-risk or 1 + QTc > threshold | ADR-0013 | `checks/c09_c10_burden.evaluate_qt`, policy `qt` | golden `C10-001…020` |
| SPEC-C11 lab–drug checks with thresholds as rule data | ADR-0013 | `checks/c11_to_c14.evaluate_lab_drug`, KB `lab_drug` set | golden `C11-001…020` |
| SPEC-C12 pregnancy / lactation flags when status known | ADR-0013 | `checks/c11_to_c14.evaluate_pregnancy`, `context/mapping.pregnancy_status` | golden `C12-001…021`, `test_phase6::test_pregnancy_status_mapping` |
| SPEC-C13 AWaRe Watch/Reserve; antibiotics without indication | ADR-0013 | `checks/c11_to_c14.evaluate_aware`, `DraftOrder.indication_codes` | golden `C13-001…020`, `test_phase6::test_c13_reports_kb_gap_*` |
| SPEC-C14 polypharmacy ≥ 5 / ≥ 10, never interruptive | ADR-0013 | `checks/c11_to_c14.evaluate_polypharmacy`, `prioritise._tier` | golden `C14-001…020`, `test_phase6::test_c14_is_always_info_tier` |
| AC-2 "no issues" only when every check performed | ADR-0013 | `EngineResult.may_state_no_problems` | `test_engine::test_may_state_no_problems_only_with_complete_data`, `::test_never_claims_no_problems_when_any_check_incomplete`, `property::test_never_silent_when_incomplete` |
| SPEC-QA ≥ 20 golden cases per check | — | `tests/golden/` (304 cases) | `test_golden::test_at_least_20_cases_per_implemented_check` (all 14) |

## Phase 7: SMART app

| Requirement | Design | Code | Tests |
|---|---|---|---|
| SPEC-FE React + TS + Vite, TanStack Query, accessible components (WCAG 2.2 AA) | ADR-0014 | `web/` | `web/src/**/*.test.ts(x)` (71), axe-core on every screen |
| SPEC-FE SMART on FHIR v2 launch | ADR-0014 | `web/src/auth/smart.ts`, `launch.html` | `smart.test.ts` (PKCE RFC 7636 vector, state single-use, S256 required, refresh) |
| SPEC-FE prescription panel with live alerts | ADR-0014 | `features/prescribe/*`, `features/alerts/AlertsPanel.tsx` | `PrescriptionPanel.test.tsx` |
| SPEC-FE alert detail (source, rationale, evidence label per medicine, streamed explanation) | ADR-0014 | `features/alerts/AlertDetail.tsx`, `api/sse.ts` | `screens.test.tsx` "alert detail", `api.test.ts` SSE |
| SPEC-FE override dialog (coded reasons + free text) / SPEC-S10 | ADR-0014 | `features/override/OverrideDialog.tsx`, `GET /v1/config/ui` | `PrescriptionPanel.test` override + accept/modify |
| SPEC-FE patient medication timeline | ADR-0014, ADR-0007 | `reconciliation.timeline`, `GET /v1/patients/{id}/medication-timeline`, `features/timeline/*` | `unit/test_phase7_api.py::test_timeline_matches_reconcile`, `integration/test_phase7_pg.py::test_timeline_*`, `screens.test` timeline |
| SPEC-FE admin KB release manager | ADR-0003, ADR-0014 | `features/kb/KbReleasesPage.tsx`, `POST /v1/kb/releases/{id}/retire` | `screens.test` KB manager, `test_phase7_pg::test_failed_gates_are_recorded_and_retire_route` |
| SPEC-FE override analytics dashboard | ADR-0010, ADR-0014 | `features/analytics/AnalyticsPage.tsx` | `screens.test` analytics |
| AC-2 never "no issues" when a check was NOT_PERFORMED (UI) | ADR-0014 | `web/src/lib/coverage.ts` | `coverage.test.ts` (flag, partial, missing check, findings) |
| SPEC-P3 never block prescribing; say what failed (UI) | ADR-0014 | `components/common.ErrorNotice` | `PrescriptionPanel.test` "check unavailable" |
| SPEC-S2 doctor confirms extracted drafts (UI) | ADR-0012, ADR-0014 | `FreeTextExtract.tsx`, `lib/drafts.rowFromExtracted` | `PrescriptionPanel.test` free text, `drafts.test` |
| SPEC-S4.5 clinician selects among candidates (UI) | ADR-0005, ADR-0014 | `DraftOrderEditor.MappingStatus` | `PrescriptionPanel.test` candidate selection |
| API contract stays in sync with the UI | ADR-0014 | `scripts/export_openapi.py`, `scripts/export_ui_fixtures.py`, `npm run api:check` | CI `lint` + `web` jobs |

## Phase 8: operations, degradation, performance, compliance

| Requirement | Design | Code | Tests |
|---|---|---|---|
| SRS-F04 / SRS-S03 Terminology down → cached maps + warning | ADR-0015 §1 | `context/terminology.py`, `checks/helpers.hierarchy_reasons`, workflow S4 | `unit/test_terminology` (25), golden `C04-022..024`, `chaos/test_killed_services::test_terminology_killed` |
| SRS-S03 Kill LLM, terminology, FHIR (+ Redis, DB, KB) and assert degradation | ADR-0015 §2–3 | `common/breaker.py`, `context/cache.redis_client`, `common/db.create_engine` | `chaos/test_killed_services` (6 rows, real processes), `unit/test_breaker` |
| SRS-P01 p95/p99 at 200 req/s per pod | ADR-0015 §5 | `agent_api/serve.py`, `tests/load/*` | k6 `check_load.js` (CI reduced rate; staging Job authoritative) — target not yet demonstrated |
| SRS-P05 HPA, PDB, probes, blue-green | ADR-0015 §3, §7 | `infra/helm/som-polypharmacy` | CI `infra` job (helm lint/template, kubeconform), `helm test` |
| SPEC-OBS Prometheus metrics, Grafana, Loki, OTel | ADR-0015 §8 | `common/metrics.py`, `common/ops_server.py`, `scripts/build_dashboards.py`, `infra/observability` | `unit/test_metrics`, `unit/test_ops`, dashboards drift check |
| SRS-SEC04 Audit chains at load (sharded) | ADR-0015 §4 | `agent_api/audit.py`, migration 0005 | `integration/test_app_pg::test_sharded_chains_*`, `unit/test_persistence_units::test_audit_shard_*` |
| SRS-SEC07 Indian region only | — | `infra/terraform/variables.tf` | `terraform validate` (CI) |
| SPEC-QA Schemathesis fuzzing of the OpenAPI | — | — | `contract/test_openapi_fuzz` (every operation; no 5xx except documented 503; problem+json; no input echo) |
| SRS-F11 SMART launch end to end in a browser | ADR-0014 | `tests/chaos/fakes.smart_app`, `tests/e2e/stack.py` | `web/e2e/smart-launch.spec.ts` (Playwright: launch, live check, axe with contrast, 320 px reflow, forged state, override) |
| SRS-F15 Validation-study export (de-identified) and scoring | allow-list de-identification, keyed pseudonyms, relative days, minimum cohort | `services/validation/study.py`, `services/validation/cli.py` (`som-study`) | `unit/test_validation_study`, `integration/test_app_pg::test_validation_study_export_from_database` |
| DPDP storage limitation: audited retention purge | `docs/compliance/data-retention.md` | `services/ops/retention.py`, migration 0006, Helm `retention.yaml` | `integration/test_retention_pg` |
| DPDP Data Principal rights: per-patient export and erasure; no raw patient reference in the immutable audit chain | `docs/compliance/data-retention.md` | `services/ops/retention.export_patient`, `erase_patient`, `services/agent_api/audit.patient_pseudonym` | `integration/test_retention_pg::test_patient_export_and_erasure` |
| SRS-P01 / SRS-F02 FHIR batch fetch (one round trip; same per-source degradation) | ADR-0015 §9 | `context/fhir_client.FHIRClient.batch`, `collect`; `context/service._fetch_batch` | `unit/test_fhir_batch` (parity, 7→1 round trips, per-source failure, not found, fallback, response validation) |
