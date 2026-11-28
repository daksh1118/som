# Phase 2 report: normaliser + rule engine (C01, C02, C03, C05, C07) + golden/property tests

Date: 2026-11-28 · Rule engine 0.2.0 · Check policy 0.2.0

## Built

| Area | Contents |
|---|---|
| Normaliser (`services/normalizer`) | S4 resolution order: SNOMED/KB code → exact brand → exact ingredient name/synonym → pg_trgm-compatible fuzzy → clinician selection. FDC decomposition. Strengths in UCUM base units. Safety rules on fuzzy auto-accept (ADR-0005). Closed UCUM subset with exact-fraction conversions, creatinine µmol/L ↔ mg/dL. `PgTrgmCandidateSearch` (DB parity) |
| Engine (`services/rule_engine`) | Pure `evaluate(input, kb, policy)`. All 14 catalogue checks are always reported: unimplemented → NOT_PERFORMED with the planned phase, and a crashing check is contained as NOT_PERFORMED. Every result is stamped with input hash, engine version, policy version + checksum, and KB id/version/checksum. `may_state_no_problems` is the only "no problems" predicate |
| C01 | Same ingredient across medicines incl. inside FDCs (one finding per ingredient); same ATC-4 class across medicines; ATC-4 and ingredient-pair allow-lists; renewals (`replaces`) and historical records excluded |
| C02 | Pairwise ingredient-level DDI (symmetric O(1) lookup), KB severity / mechanism / management / evidence / source; intra-FDC pairs off by default (policy) |
| C03 | Direct, class (primary member) and cross-reactivity (cross member → warning) matches; refuted / entered-in-error / inactive ignored; allergy data unavailable → NOT_PERFORMED; unmapped allergy → PARTIAL; empty list → explicit note |
| C05 | CKD-EPI 2021 and Cockcroft–Gault in Decimal (exact, platform independent). Latest creatinine within the 90-day window; weight within 180 days; adult-only. Missing, stale, future, preliminary or unsupported-unit data → NOT_PERFORMED / PARTIAL with reasons |
| C07 | Per-dose and per-day limits by route and age group (no cross-group fallback); count, volume and mass doses; PRN maximums; cumulative same-ingredient totals across products with lower-bound reporting |
| Check policy | `knowledge_base/rules/check_policy.yaml` + generated JSON Schema (drift-checked). Holds engine severities, windows, age bands and LOINC sets (ADR-0006) |
| Golden suite | `tests/golden/*.yaml`: **119 cases** (C01 24, C02 22, C03 23, C05 24, C07 26), exact-match comparison, run through the real normaliser. `GoldenSuiteGate` is now a **mandatory** gate in `som-kb activate` |
| CI | Per-package coverage gate script; uninstrumented latency-budget step |

## Test results (local, Windows, Python 3.12.13; PostgreSQL 16.2 embedded, `SOM_TEST_SKIP_TRGM=1`)

```
ruff / mypy --strict (85 files) / bandit   clean, 0 findings
pytest                                     437 passed, 2 skipped (with DB)
  golden cases                             119 passed
  property tests (Hypothesis)              15 (eGFR/CrCl monotonicity, unit round trips,
                                           DDI permutation symmetry, cumulative additivity,
                                           "never silent when incomplete")
coverage (gate)                            rule_engine 99.65 % lines / 95.88 % branches
                                           normalizer  98.78 % lines / 98.78 % branches
rule evaluation, 30 meds, 63 findings      median ≈ 14 ms, p95 ≈ 17 ms  (budget 20 ms)
```

Skipped locally, expected to run in CI: `test_pg_trgm_parity` (needs the pg_trgm extension)
and the perf test under coverage (it runs in its own uninstrumented step).

### Problems found and fixed during the phase

* **Boundary rounding:** "every 8 h" was 2.999… administrations a day, because `1/24` was
  rounded to 28 digits. Unit factors are now exact fractions. Golden C07-026 covers it.
* **Performance:** the first measurement was p95 32 ms. Profiling showed 43,500 deep
  Pydantic equality comparisons in scope building. Fixed by computing the scope once with
  identity, caching ingredient ids and hoisting lookups out of the C02 pair loop.
* Two of my hand-computed eGFR "reference" values were wrong. The code was right; the
  test now also compares against an independent floating-point implementation.

## Open TODO(clinical-review) items

1. **Every value in `check_policy.yaml`:** engine severities (duplication major/moderate,
   allergy class/cross, renal action → severity, dose exceedances), current-medicine labels
   (should `unknown` count?), age bands (adult 18, older adult 65), weight look-back of 180 days,
   LOINC code sets.
2. All 119 golden cases need pharmacist review. Expected results encode engine behaviour
   over synthetic data. Real-KB suites must be authored per KB source. The gate refuses
   unreviewed cases for non-synthetic releases.
3. **Allergy semantics:** should an allergy to a *cross* member propagate to the class? The
   engine currently propagates only from primary members (see C03-018: aspirin).
4. Intra-FDC interaction pairs are off by default. Confirm.
5. Cockcroft–Gault uses actual body weight, per the spec formula; there is no ideal or
   adjusted weight. Confirm.
6. Paediatric renal estimation (e.g. Schwartz) and weight-based paediatric dose limits are
   not implemented. Both are reported as "not applicable" or "no limit", never silently skipped.

## Decisions needed from you

1. **Fuzzy auto-accept:** keep the extra safety rules (runner-up margin 0.05; numbers in
   the text must match the strength), or use the threshold alone as the spec literally says?
   I recommend keeping them.
2. **Display language of finding summaries:** they are deterministic English templates
   now. Hindi/Hinglish come from the LLM in Phase 5 (verified), with a template fallback.
   Do you also want Hindi templates as the fallback?
3. Phase 1 decisions 1–7 are still open (KB vendor, CDCI access, care-relationship source,
   override window N, registry/region, LLM model, per-tenant KB overlays).

## Next: Phase 3

FHIR R4 context fetch (Patient, MedicationRequest/Dispense/Statement, AllergyIntolerance,
Condition, Observation) with Redis caching, S5 reconciliation labels with evidence,
`POST /v1/checks` and `GET /v1/checks/{id}`, persistence of check runs and findings
(including the policy checksum), and the hash-chained audit table.
