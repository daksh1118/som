# ISO 14971 hazard log (seed; Phase 8 completes the risk file)

Severity and probability ratings are TODO(clinical-review). They need a clinical safety
officer.

| ID | Hazard / hazardous situation | Cause | Risk controls implemented | Verification |
|---|---|---|---|---|
| H-KB-01 | Alert generated from KB content altered after approval | DB tampering, operator error | Immutability triggers; checksum re-verified on every load; tampered release rejected at reload while the previous release stays loaded | `test_triggers_block_*`, `test_verify_detects_tampering`, `test_watcher_keeps_previous_release_on_bad_reload` |
| H-KB-02 | Unreviewed KB content used clinically | Self-approval, skipped review | Four-eyes approval (role + not the importer, DB CHECK); activation gates | `test_activation_rules`, `test_cli_import_list_and_self_approval_refused` |
| H-KB-03 | Synthetic test data used on real patients | Misconfiguration | Synthetic label enforced; production interlock; registry and repository refuse synthetic | `test_production_interlocks_*`, `test_synthetic_refused_when_disallowed` |
| H-KB-04 | Silent absence of checks ("no problems") when the KB is missing | KB not loaded, release retired | `KBNotLoadedError` → 503 "Medication safety check unavailable"; KB unloaded when no release is active | `test_empty_registry_raises_not_loaded`, `test_watcher_hot_reload_lifecycle` |
| H-KB-05 | Ambiguous rule match (two renal rules apply) | Overlapping ranges in source data | Overlap rejected at import | `test_overlapping_renal_ranges` |
| H-KB-06 | Wrong ingredient composition of an FDC | Data error | FDC flag / ingredient-count consistency check; every product needs ≥ 1 ingredient | `test_fdc_flag_consistency` |
| H-SEC-01 | PHI disclosed through logs, traces or error responses | Developer error | PHI filter (keys + patterns + pseudonymisation); span exceptions record type only; validation errors omit values | `test_logs`, `test_tracing`, `test_errors_http` |
| H-SEC-02 | Cross-tenant or out-of-care-team access to medication data | Authorisation flaw | ABAC: tenant, facility and care-team checks; admins have no clinical access | `test_abac_matrix` |
