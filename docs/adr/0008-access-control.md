# ADR-0008: Patient access (ABAC) and degradation when access can't be verified

* Status: accepted, pending the care-relationship-source decision (A15)
* Date: 2026-11-28

## Decision

1. A check that reads stored patient data needs: the same tenant, a clinical role, the
   patient's `managingOrganization` among the caller's facilities, and a care
   relationship.
2. Care relationship (default `fhir_careteam`, mandatory in production): the token's
   SMART `fhirUser` is a participant of an *active* CareTeam for the patient. The
   `facility` mode (facility match only) exists for development and is refused in production.
3. `system` service accounts (event worker, CDS client) skip the care-team check within
   their tenant.
4. If access **can't be verified** (CareTeam search fails) or the patient record can't be
   fetched, the check still runs **on the draft orders only**, with no stored data
   read, plus a banner. Prescribing is never blocked, and nothing about the patient is
   disclosed.
5. Reading a stored result (`GET /v1/checks/{id}`): the requester, an auditor (same
   tenant), or a clinician with a verified care relationship. If verification is
   impossible, the read **fails closed** (503).
6. Row-level security (`app.tenant_id`) is the second, database-enforced tenant boundary.
   The application connects as a non-owner role (`som_app`), so RLS is always applied.
