# IEC 62304 traceability matrix (living document)

Requirement ids: `SPEC-*` cite sections of the specification (`prompt.md`). The SRS
(Phase 8) will assign formal `SRS-*` ids and this table will be re-keyed.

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
