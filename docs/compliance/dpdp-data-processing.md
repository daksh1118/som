# Data processing notes — Digital Personal Data Protection Act, 2023 (India)

Status: engineering notes to support the legal assessment. TODO(legal-review): counsel must
confirm the roles, the lawful basis and the obligations below, including the DPDP Rules and
their commencement dates, and any sector rules for health data.

## Roles (proposed)

* **Data Fiduciary:** the hospital or health system deploying SOM. It decides why and how patient
  data is processed (clinical care).
* **Data Processor:** the operator of SOM (if not the hospital itself), processing only on the
  hospital's documented instructions under a processing contract.
* **Data Principal:** the patient.

## Processing inventory

| Data | Source | Purpose | Stored by SOM? | Retention |
|---|---|---|---|---|
| Medication orders, dispenses, statements; allergies; conditions; labs; age, sex, pregnancy status | Hospital FHIR server (incl. ABDM-sourced records held there) | Medication-safety check for the treating clinician | **Yes**: the engine input snapshot inside `check_run` (needed for reproducibility) | `docs/compliance/data-retention.md` |
| Draft orders, free-text dictation | Clinician | Same | Draft orders yes (input snapshot); free text is not stored, only the confirmed drafts | Same |
| Findings, clinician actions (incl. override comments) | SOM | Same; safety analytics; audit | Yes | Same |
| Clinician identity (token subject, department) | Identity provider | Access control, audit, override analytics | Yes | Same |
| Pseudonymised patient id (HMAC) | Derived | Operations telemetry | In metrics, logs and traces | Telemetry retention ≤ 30 days (proposal) |

Data minimisation: S3 fetches only the resource types the checks need; the look-back window is
configuration (`history_lookback_days`). Telemetry never carries raw identifiers or free text.

## Obligations → controls

| Obligation (DPDP Act 2023) | Control in SOM | Gap / decision |
|---|---|---|
| Lawful processing (consent or a legitimate use) | Processing only within treatment of the patient by their care team (ABAC on CareTeam) | Counsel to confirm the lawful basis for clinical care and for analytics |
| Purpose limitation | Results are used for the check, audit and safety analytics only; analytics are aggregated per rule and department | The validation study uses `som-study export` (allow-list de-identification, keyed pseudonyms, no dates, minimum cohort). Ethics approval and confirmation that the output counts as de-identified are still needed (TODO(privacy-review)) |
| Data minimisation and accuracy | Minimal resource set; evidence labels show the provenance of each medicine | — |
| Storage limitation (erase when the purpose is served) | Retention policy drafted; audited purge job (off until periods are set) | Periods: legal decision |
| Reasonable security safeguards | Encryption (TLS 1.3, KMS AES-256), RLS, ABAC, audit chains, no PHI in telemetry, threat model, ASVS L2 | Penetration test pending |
| Breach intimation to the Board and to affected Data Principals | Audit chains and alerts support investigation; runbook incident section | The hospital's breach process must include SOM; contacts TBD |
| Data Principal rights (access, correction, erasure, grievance) | Requests flow through the hospital. Access: `--export-patient` writes everything SOM stored about the patient (audited). Erasure: `--erase-patient` deletes the patient's check runs, findings, actions and related rows (dry run first; audited). Audit-chain entries are immutable but hold only a keyed pseudonym of the patient | Legal to confirm that a keyed pseudonym in the immutable audit trail is acceptable after erasure (otherwise: crypto-shredding). Correction: SOM stores no source records; corrections happen in the EHR/FHIR server |
| Processor engagement under a valid contract | — | Contract template needed |
| Cross-border transfer | All data and telemetry stay in Indian regions (Terraform region validation) | — |
| Significant Data Fiduciary duties (DPIA, audits, DPO), if notified | DPIA inputs: this file, threat model, hazard log | Hospital decision |
| Children's data (verifiable parental consent) | Paediatric patients are processed as part of their care | Counsel to confirm how this applies to treatment data |
