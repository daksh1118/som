# ADR-0006: Engine thresholds live in a versioned, checksummed check policy

* Status: accepted
* Date: 2026-11-28

## Context

Principle 4 requires that any past result can be re-created from `(input_hash,
engine_version, kb_release_id)`. Severities the engine assigns (e.g. for duplication),
look-back windows (creatinine 90 days), age bands and LOINC code lists all change
results. If they lived in environment variables, two pods could give different results
for the same triple.

## Decision

* `knowledge_base/rules/check_policy.yaml` holds every non-KB value a check reads. It is
  validated by Pydantic and by a generated JSON Schema (`check_policy.schema.json`, with
  a drift check in CI).
* Every `EngineResult` carries `policy_version` and `policy_checksum` alongside
  `engine_version`. The reproducibility key is effectively
  `(input_hash, engine_version + policy_checksum, kb_release_id)`.
* Environment configuration (`ClinicalThresholds`) keeps only values used **outside** the
  engine: normaliser confidence and margin (their effect is captured in the input
  snapshot), the dispense grace period (also captured in the input labels), and the
  override suppression and prioritisation modifiers (Phase 4; these move into the policy
  when tiering is implemented).

## Consequences

Changing a severity is a reviewed change to a versioned file, not a configuration
toggle. Persisted check runs (Phase 3) must also store the policy checksum.
