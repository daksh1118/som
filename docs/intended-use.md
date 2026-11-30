# Intended use

> SOM Polypharmacy Safety Agent identifies potential medication-related problems
> (duplications, interactions, allergy conflicts, dose and organ-function concerns,
> and age-related prescribing risks) and presents them, with their source and rationale,
> to a qualified clinician for review. It does not diagnose, prescribe or replace
> clinical judgement.

## Users and setting

* **Primary users:** doctors prescribing in Indian hospitals and OPDs.
* **Secondary users:** clinical pharmacists.
* **Administrative users:** KB release managers and auditors. They configure and audit
  the service and have no clinical access to patients.
* **Integration:** ABDM (ABHA) and FHIR R4 systems, through CDS Hooks 2.0 and SMART on FHIR v2.

## What it does not do

The service never changes a prescription, never makes a treatment decision, never
calculates a dose for prescribing, and never blocks prescribing, including when the
service itself is unavailable.

## Regulatory status

TODO(regulatory-review): map this intended use to the CDSCO Medical Device Software risk
classes (A–D). Engineering analysis: `docs/regulatory/cdsco-classification.md`.
