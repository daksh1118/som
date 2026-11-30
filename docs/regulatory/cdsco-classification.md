# Regulatory note — CDSCO medical device software classification

Status: engineering analysis to support the regulatory assessment. **TODO(regulatory-review):**
a regulatory affairs professional must confirm the classification against the Medical Devices
Rules, 2017 and the current CDSCO guidance and notifications for software, before any clinical
deployment. Nothing here is a regulatory determination.

## Intended use (from `docs/intended-use.md`)

Identifies potential medication-related problems and presents them, with source and rationale,
to a qualified clinician for review. It does not diagnose, prescribe or replace clinical
judgement, never changes orders, and never blocks prescribing.

## Characterisation (IMDRF SaMD framework, used as a reference)

| Factor | Assessment |
|---|---|
| Significance of the information | **Informs clinical management**: alerts and rationale for a clinician who decides. It does not drive treatment (no automatic actions) and does not diagnose |
| Healthcare situation | **Serious**: adverse drug events from polypharmacy can cause serious harm (inpatients, older adults, renal/hepatic impairment, pregnancy) |
| IMDRF category | Inform × serious → **category II** |
| Factors that would raise the risk | Autonomous order changes; blocking or "hard stop" behaviour; claims that "no alert means safe"; dose calculation for prescribing; use without clinician review. The design and the UI wording exclude each of these (SRS-S01, SRS-S02) |

## Mapping to CDSCO risk classes (A–D) — for review

The Medical Devices Rules, 2017 use risk classes A (low) to D (high). On the analysis above, the
software would plausibly sit in a **low-moderate (B)** or **moderate-high (C)** class, depending
on how CDSCO's rules for standalone software weigh "informs management of a serious condition".
Class C is the conservative planning assumption until the review. It is the basis for the quality
system effort (ISO 13485 QMS, ISO 14971 risk file, IEC 62304 lifecycle, IEC 62366-1 usability
file, clinical evaluation / performance evaluation).

## Evidence prepared in this repository

* Intended use, SRS (`docs/srs.md`), architecture (`docs/architecture.md`).
* ISO 14971 hazard log (`docs/risk/hazard-log.md`), IEC 62304 traceability (`docs/traceability.md`).
* IEC 62366-1 usability notes (`docs/usability/alert-ui.md`).
* Verification: golden clinical suite, property tests, contract tests, chaos, load, e2e.
* Cybersecurity: STRIDE, ASVS L2 self-assessment, SBOMs.

## Gaps before submission

* Clinical evaluation: the dual-clinician validation study (sensitivity, PPV, false alerts per
  patient, missed major problems, review time) on de-identified data.
* Pharmacist sign-off of every golden case and the licensed KB's content.
* Formative and summative usability evaluation.
* QMS procedures (design control, CAPA, post-market surveillance, vigilance reporting).
