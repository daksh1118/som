# ABDM consent handling

Status: design note. TODO(legal-review / ABDM integration review). Nothing in this note is
implemented beyond what is stated as such.

## Position of SOM in the ABDM flow

SOM does **not** act as a Health Information User (HIU) or Provider (HIP) and does not call ABDM
gateways. The hospital's HIU requests records through the ABDM consent manager, receives them
under a consent artefact, and stores them in its FHIR server. SOM reads the hospital FHIR server
for the patient being treated (S3).

Consequence: SOM can only honour ABDM consent terms if the hospital's FHIR server marks
ABDM-sourced resources with the consent terms that govern them.

## Requirements on the integration (proposed)

1. ABDM-sourced resources carry provenance: `meta.tag` / `meta.security` with the consent artefact
   id, the purpose of use, and the consent expiry ("data erase at").
2. SOM's context fetch (S3) excludes resources whose consent has expired, or whose purpose doesn't
   cover care management. Excluded resources make the affected source "partial", with a reason,
   so a check never silently relies on absent data. **Not implemented**: needs the tagging
   convention agreed with the hospital (decision needed).
3. SOM never re-shares ABDM-sourced data. Results are stored for audit and reproducibility under
   the hospital's retention policy. Whether stored input snapshots containing ABDM-sourced data
   must be erased at consent expiry is a legal question (TODO(legal-review)); the crypto-shredding
   design in `docs/compliance/data-retention.md` would support it.
4. The SMART app shows the evidence source of each medicine (prescription, dispense, patient
   report); ABDM-sourced records would be labelled as external records (UI change pending the
   tagging convention).

## Identifiers

ABHA numbers and addresses are identifiers: they are pseudonymised like any patient identifier
in telemetry, and the log pipeline drops lines with long digit runs as a backstop.
