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
