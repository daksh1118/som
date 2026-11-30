# Data retention policy (draft)

Status: proposal for the hospital's legal and records team. TODO(legal-review): retention
periods must follow the medical-records obligations that apply to the deploying hospital (state
and national rules, accreditation, medico-legal limitation periods) and the DPDP Act's storage
limitation. **No automated purge is implemented yet** (decision needed).

| Data | Where | Proposed retention | Why | Disposal |
|---|---|---|---|---|
| Check runs (input snapshot, result), findings | PostgreSQL `app.check_run`, `app.finding` | Same as the medical record it supports (hospital policy) | Reproducibility, medico-legal review, safety investigations | Purge job by `started_at` (to build); crypto-shredding (below) |
| Clinician actions (overrides, comments) | `app.clinician_action` | Same as check runs | Accountability | Same |
| Audit hash chains | `app.audit_chain`; WORM export to S3 Object Lock | Longest of the above + investigation window; WORM archive `audit_archive_retention_years` (default 10, placeholder) | Tamper evidence | Chains are never edited. Archive, then drop whole partitions by age once archived and verified |
| FHIR outbox (DetectedIssue, AuditEvent bundles) | `app.fhir_outbox` | 30 days after successful delivery | Delivery retries only | Delete delivered rows |
| Idempotency records | `app.idempotency`, Redis | 24 h (Redis TTL); DB rows 30 days | Retry safety | TTL / purge |
| Context cache | Redis | 300 s TTL (`context_ttl_s`) | Performance | TTL |
| Terminology maps (no PHI) | Redis, process memory | 30 days (`cache_ttl_s`) | Degradation | TTL |
| KB releases | `kb.*` | Indefinitely (they explain historic results) | Reproducibility | Never deleted (retired) |
| Metrics, traces, logs (pseudonymised) | Prometheus, Tempo, Loki | Metrics 13 months; traces 7 days; logs 30 days (proposal) | Operations | Store retention settings |
| Backups | AWS Backup / RDS PITR | PITR 35 days; daily backups 365 days (placeholder) | Recovery | Lifecycle rules (Terraform) |

## Erasure and append-only audit

Patient-level erasure (on the hospital's instruction) conflicts with append-only, hash-chained
audit. Proposal: **crypto-shredding**. Patient-identifying fields in check runs are encrypted with
a per-patient data key (envelope-encrypted by KMS). Erasure destroys the key; the chain entries,
which hold no clinical free text, stay verifiable. Status: design only; needs an ADR and a
migration. Until then, erasure means deleting check runs and findings and keeping the audit
chain entries, which reference only identifiers and outcomes.
