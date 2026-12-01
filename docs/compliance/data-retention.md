# Data retention policy (draft)

Status: proposal for the hospital's legal and records team. TODO(legal-review): retention
periods must follow the medical-records obligations that apply to the deploying hospital (state
and national rules, accreditation, medico-legal limitation periods) and the DPDP Act's storage
limitation. The purge job exists (`services/ops/retention.py`, Helm CronJob `retention`) but is
**off**: every period is unset until the hospital decides them.

| Data | Where | Proposed retention | Why | Disposal |
|---|---|---|---|---|
| Check runs (input snapshot, result), findings | PostgreSQL `app.check_run`, `app.finding` | Same as the medical record it supports (hospital policy) | Reproducibility, medico-legal review, safety investigations | Purge job by `started_at` (`SOM_RETENTION__CHECK_RUNS_DAYS`); crypto-shredding for per-patient erasure (below) |
| Clinician actions (overrides, comments) | `app.clinician_action` | Same as check runs | Accountability | Deleted with their check run |
| Audit hash chains | `app.audit_chain`; WORM export to S3 Object Lock | Longest of the above + investigation window; WORM archive `audit_archive_retention_years` (default 10, placeholder) | Tamper evidence | Chains are never edited. Archive, then drop whole partitions by age once archived and verified |
| FHIR outbox (DetectedIssue, AuditEvent bundles) | `app.fhir_outbox` | 30 days after successful delivery | Delivery retries only | Delete delivered rows |
| Idempotency records | `app.idempotency`, Redis | 24 h (Redis TTL); DB rows 30 days | Retry safety | TTL / purge |
| Context cache | Redis | 300 s TTL (`context_ttl_s`) | Performance | TTL |
| Terminology maps (no PHI) | Redis, process memory | 30 days (`cache_ttl_s`) | Degradation | TTL |
| KB releases | `kb.*` | Indefinitely (they explain historic results) | Reproducibility | Never deleted (retired) |
| Metrics, traces, logs (pseudonymised) | Prometheus, Tempo, Loki | Metrics 13 months; traces 7 days; logs 30 days (proposal) | Operations | Store retention settings |
| Backups | AWS Backup / RDS PITR | PITR 35 days; daily backups 365 days (placeholder) | Recovery | Lifecycle rules (Terraform) |

## Erasure and append-only audit

Patient-level erasure (on the hospital's instruction) is implemented as deletion of the patient's
check runs, findings, clinician actions, outbox and idempotency rows through the purge path
(`--erase-patient`, dry run first, recorded as `retention.erased`). The hash-chained audit trail
can't be edited, so it never stores the patient reference in clear. Audit events carry
`pid:` + HMAC-SHA256(patient reference) under the patient-id key held in the secret store.
After erasure the chain keeps only that keyed pseudonym, with identifiers of runs and outcomes.

TODO(legal-review): whether a keyed pseudonym in an immutable audit trail is acceptable after an
erasure request. If not, the fallback is **crypto-shredding**: per-patient data keys
(KMS-wrapped) for the pseudonyms, destroyed on erasure. Design only; it would need an ADR and a
migration. Audit entries written before the pseudonymisation change (none in production) contain
raw references.

## How the purge job works

* Runs as a login in `som_retention` (migration 0006). The append-only triggers let only that role
  delete, only in a transaction that sets `app.retention_purge`. Updates stay impossible for every
  role; the application role has no DELETE privilege; the audit chain is never deletable.
* Per tenant, in batches, oldest first: expired check runs with their findings, clinician actions,
  outbox rows and idempotency records; delivered outbox rows and idempotency records past their
  own periods.
* Each batch appends a `retention.purged` event (cutoff and counts) to the tenant's audit chain
  in the same transaction, so the deletion itself is tamper-evidently recorded.
* Dry run by default: `python -m services.ops.retention --tenants t1` reports counts; `--execute`
  deletes. In Helm: `retention.enabled`, `retention.execute`.
* Verified by `tests/integration/test_retention_pg.py` (dry run, cutoff respected, cascade,
  audit event, chain still verifies, and the role, mode and audit-chain guards).
