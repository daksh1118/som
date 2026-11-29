# ADR-0007: Active-list reconciliation (S5) labels and evidence

* Status: accepted (reviewers: TODO(clinical-review))
* Date: 2026-11-28

## Context

Prioritisation (S7) treats "confirmed or draft" medicines differently from "likely" or
"unknown" ones. The specification gives the inputs (request status and validity, last
dispense + days supply + grace, patient-reported statements) but not the exact rules.

## Decision

Each record is classified at `as_of` as positive, terminal or indeterminate
(`services/context/reconciliation.py`). Records for the same medicine are grouped by KB
product. A generic, ingredient-level record joins the single product group with the
same ingredient set.

| label | rule |
|---|---|
| `confirmed_active` | positive **prescribed or dispensed** evidence, with no terminal record dated after the latest such evidence |
| `likely_active` | positive evidence contradicted by a later terminal record, **or** patient-reported only |
| `unknown` | only indeterminate evidence (on-hold, draft, intended, unknown status; dispense without days supply), possibly with terminal records |
| `historical` | only terminal evidence |

* Dispense coverage = `whenHandedOver + daysSupply + grace` (grace 30 days, configurable).
* `entered-in-error` records are dropped.
* An unknown route is recorded as `unknown`, **never** assumed oral, so C07 reports it.
* `unknown` medicines are included in checks (policy `current_activity_labels`). They
  will usually tier as passive in Phase 4.

## Consequences

* A drug prescribed elsewhere and only reported by the patient is checked, but labelled
  `likely_active`.
* Property tests guarantee order independence and that a current prescription is never
  labelled historical or unknown.
