# ADR-0013: Explicit criteria and Phase 6 checks as typed data

* Status: accepted (all content TODO(clinical-review))
* Date: 2026-11-30

## Decision

* `kb.criteria_rule.logic_json` is a **discriminated union** of typed shapes
  (`knowledge_base/criteria.py`), each allowed only in specific criteria sets:
  `ingredient_in_older_adult`, `duplicate_class`, `drug_with_condition`,
  `drug_with_egfr_below`, `condition_without_drug` (START), `ingredient_score` (ACB),
  `qt_category`, `aware_category`, `pregnancy_category`, `lab_threshold`, `lab_missing`.
  A rule that doesn't validate, or that references an unknown ingredient, fails KB import.
  The JSON Schema is generated and drift-checked.
* New criteria sets `pregnancy`, `lactation` and `lab_drug` (migration 0004) carry C12/C11
  content as KB data. Thresholds live in the rules, not in code.
* Check behaviour that is not KB content lives in the versioned check policy (0.4.0):
  Child-Pugh bands and class cut-offs, liver/ascites/encephalopathy code lists, QTc
  threshold, ACB flag, polypharmacy counts, AWaRe severities, childbearing age band.

## Semantics worth reviewing

| check | rule |
|---|---|
| C04 | ICD-10 conditions match rules by category prefix (K25 matches K25.3). SNOMED matches exactly; subsumption via the terminology service comes later |
| C06 | Child-Pugh only with recorded chronic liver disease. Coded ascites/encephalopathy score 2 when present (codes don't grade). Missing components → score range, PARTIAL, and only rules for the lowest possible class applied |
| C08 | From age 65. START rules raise *potential omissions* with no medicine attached |
| C09 | Distinct ingredients counted once; drugs absent from the scale score 0 by definition |
| C10 | ≥ 2 distinct known-risk drugs, or 1 + QTc > 500 ms (30-day look-back). One known-risk drug without a QTc → PARTIAL |
| C11 | Each rule evaluated independently. Missing labs make the threshold rule unevaluable (PARTIAL), and the absence of monitoring is itself a finding when a `lab_missing` rule exists |
| C12 | Applies only when status is known. Unknown status in a possibly pregnant / lactating patient (female or sex unknown, age 12–55 or unknown) → PARTIAL |
| C13 | Watch / Reserve / not-recommended flagged. Draft antibiotics need a linked indication. An antibiotic with no AWaRe category in the KB is a reported gap |
| C14 | Counts current entries, drafts and unmapped included. Always INFO tier (policy `info_only_checks`) |

## Consequence

With all 14 checks implemented, `may_state_no_problems` can now be true. It is true only
when every check was fully performed with complete inputs (tested).
