# ADR-0009: Check-run persistence, audit hash chain and FHIR outbox

* Status: accepted
* Date: 2026-11-28

## Decision

* **Reproducibility:** `app.check_run` stores the full canonical `input_snapshot` (not
  only its hash), together with engine version, policy version + checksum and KB release
  id/version/checksum. Re-running `evaluate(snapshot, KB, policy)` reproduces the
  `input_hash` and every finding id. An integration test proves this.
* **Append-only:** triggers reject UPDATE/DELETE/TRUNCATE on `check_run`,
  `clinician_action` and `audit_chain`. `finding` allows updates only to `tier`
  (Phase 4) and `fhir_detected_issue_ref`.
* **Audit chain:** one chain **per tenant** (row-level security makes a global chain
  unverifiable by tenants). `entry_hash = SHA-256(prev_hash ‖ canonical{seq, tenant, at,
  event})`. Appends are serialised with a per-tenant advisory lock. Verification
  pinpoints the first altered entry.
* **FHIR write-back (S9):** DetectedIssue per finding, Provenance (targets the
  DetectedIssues; entity = KB/policy/input hashes) and AuditEvent go into one transaction
  Bundle in `app.fhir_outbox`, in the same DB transaction as the run. A sender posts
  pending bundles and records failures for retry. FHIR writes never sit on the synchronous path.
* **Idempotency:** `Idempotency-Key` is required on POST. Redis gives the fast path,
  and `app.idempotency` (same transaction as the run) is the durable record. Same key +
  same body → stored response (`replayed: true`); different body → 409. A concurrent
  duplicate loses on the primary key and receives the winner's result.
* **DB down:** the result is still returned (`persisted: false` + banner). Prescribing is
  never blocked.

## Consequences

* The input snapshot contains clinical data, and it stays in the hospital-controlled
  PostgreSQL (encrypted at rest, RLS). The retention policy (Phase 8) governs deletion.
  The downgrade of migration 0002 is refused.
