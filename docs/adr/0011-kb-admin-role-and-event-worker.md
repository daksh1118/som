# ADR-0011: Separate KB-admin database role; event worker semantics

* Status: accepted
* Date: 2026-11-30

## KB administration

The clinical request path connects as `som_app`, which can only **read** `kb.*`. KB
import and activation (`POST /v1/kb/releases`, `/activate`) use a separate login, a
member of `som_kb_admin` (migration 0003), configured as `SOM_DATABASE__KB_ADMIN_URL`.
Without it, the KB admin API returns 503. A compromised or buggy clinical path therefore
cannot alter clinical knowledge. An integration test proves `som_app` is refused.
Activation still requires a pharmacist who is not the importer, plus the golden suite.

## Event worker

* Topics: `med.dispensed`, `lab.resulted`, `allergy.updated` trigger rechecks, and
  `check.completed` is published. Events carry identifiers only.
* At-least-once delivery. Consumers deduplicate by event id (Redis SET NX), and the
  recheck uses the event id as its idempotency key.
* Notify only on new or worsened problems, compared by `suppression_key` and final
  severity against the patient's previous baseline (Redis, falling back to the last stored
  run). With no baseline, everything counts as new and `baseline_known=false`.
* Malformed messages are logged and skipped. A failed recheck (e.g. KB not loaded) is
  logged and produces no notification.
* The worker also delivers the FHIR outbox (one tenant per transaction, because of RLS).
