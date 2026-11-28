# Crosswalks

These map SNOMED CT (India Drug Extension / CDCI) concept ids to ATC codes and to external
KB identifiers. They are loaded as the `crosswalk` table of a KB release.

* Each mapping records `mapped_by`, plus `verified_by` / `verified_at` once a pharmacist has
  checked it.
* The normaliser and the rule engine use only verified mappings for interruptive alerts.
  The policy itself is decided in Phase 2 (TODO(clinical-review)).
* Licensed crosswalk content belongs in the deployment's KB import pipeline, not here.
