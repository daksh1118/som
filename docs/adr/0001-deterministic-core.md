# ADR-0001: Deterministic rule engine over a versioned KB; the LLM never detects

* Status: accepted (taken from the specification)
* Date: 2026-11-28

## Context

Detection errors here are patient-safety hazards. Detection must be reproducible,
explainable and testable against a golden suite.

## Decision

Only pure-function checks over (normalised medicines, patient context, KB release) detect
problems. The LLM is limited to extraction, choosing among KB-supplied candidates, and
explaining existing findings. Every LLM output is schema-validated and verified.

## Consequences

* Every result carries `(input_hash, engine_version, kb_release_id)`, so it can be re-run exactly.
* KB content quality caps clinical quality. KB curation and pharmacist review are on the
  critical path.
