# Assumptions (recorded before Phase 1)

Each assumption can be overturned. Changing one means updating the ADR or module it names.

| # | Assumption | Where it shows up |
|---|---|---|
| A1 | Python packages live under `services.*` and `knowledge_base`, all in one `pyproject.toml` / `uv.lock`. They are deployed as one image with several entrypoints (agent-api, event-worker, som-kb). | ADR-0002 |
| A2 | Every KB content table has `release_id`, so a release is a complete immutable snapshot. The spec shows `release_id` only on `kb.interaction`. Reproducing a past finding needs the whole KB as it was at that time. | ADR-0003, `knowledge_base/models.py` |
| A3 | There is at most **one** active KB release globally. It contains merged content from several adapters. Per-tenant KB overrides (e.g. a hospital formulary) are out of scope until requested. | `uq_release_single_active` |
| A4 | "Pharmacist approval required to activate" means four-eyes: the approver holds the `pharmacist` role **and** is not the importer. The DB enforces this with a CHECK constraint and the repository enforces it too. | `repository.activate` |
| A5 | Activation gates are pluggable. The golden clinical suite (Phase 2) becomes a mandatory gate. Phase 1 activates with whatever gates the caller passes. | `ActivationGate` |
| A6 | Synthetic releases can't be activated or loaded when `allow_synthetic=false`. Production settings refuse `allow_synthetic=true` at start-up. | `Settings.assert_safe_for_environment` |
| A7 | The synthetic fixture uses **real ingredient names and ATC codes** for realism. Every SNOMED id is a `SYN-*` placeholder, every brand and manufacturer is fictitious, and every value and text is marked synthetic. Rule text is placeholder text, not clinical prose. | `knowledge_base/fixtures/synthetic_v1` |
| A8 | Age-group boundaries for dose limits (`paediatric` / `adult` / `older_adult`) are configuration. The 18-year adult boundary is TODO(clinical-review). Paediatric weight-based dosing is not modelled. | `ClinicalThresholds.adult_age` |
| A9 | Renal rule ranges are half-open (`min <= value < max`) and must not overlap per (ingredient, metric). Overlap is rejected at import so matching stays deterministic. | `bundle._renal_overlaps` |
| A10 | The UCUM unit set is a curated allow-list (mass, volume, IU, mmol, mEq, ratios such as `mg/5.mL`). Full UCUM parsing arrives with the normaliser in Phase 2. | `bundle.is_supported_ucum` |
| A11 | Patient identifiers in telemetry are pseudonymised with HMAC-SHA256 (16 hex chars), keyed by a secret from Vault/KMS. | `services/common/hashing.pseudonymise` |
| A12 | Agent pods hot-reload a newly activated release by **polling** for the active release id (default 15 s). LISTEN/NOTIFY can replace polling later without changing the registry. | `ReleaseWatcher` |
| A13 | If the active release is retired and nothing replaces it, pods **unload** the KB. Readiness then fails and CDS returns "Medication safety check unavailable", instead of continuing on a retired KB. | `ReleaseWatcher.refresh_once` |
| A14 | Keycloak tokens carry `tenant_id` and `facility_ids` claims (via protocol mappers) and realm roles `doctor`, `pharmacist`, `admin`, `auditor`, `system`. | `services/common/auth.py` |
| A15 | The ABAC care relationship is a set of care-team user ids supplied by the context service. Its source (FHIR CareTeam / Encounter.participant / HIS roster) is decided in Phase 3. | `PatientAccessContext` |
| A16 | SNOMED subsumption comes from a FHIR terminology server (Snowstorm) via `ValueSet/$expand` with ECL `>>code`. Without one, SNOMED codes match exactly, as before. | `services/context/terminology.py` |
| A17 | Kubernetes readiness uses `/health/ready?scope=pod` (KB loaded). The full readiness (KB + FHIR + DB) is for monitoring. | ADR-0015 |
| A18 | Reference cloud: AWS `ap-south-1` (DR `ap-south-2`), pending the vendor decision. | `infra/terraform` |
