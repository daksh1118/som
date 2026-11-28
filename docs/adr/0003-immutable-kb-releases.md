# ADR-0003: KB releases are immutable, checksummed snapshots

* Status: accepted
* Date: 2026-11-28

## Context

Principle 4 requires that any past alert can be re-created exactly. That needs the whole
KB as it was when the alert fired, not just the interaction table.

## Decision

1. Every `kb.*` content table has `release_id` (part of the primary key). This deviates
   from the spec's data model, which shows it only on `kb.interaction`.
2. The checksum is SHA-256 over the canonical JSON of the manifest plus every table
   sorted by canonical row form. It doesn't depend on row order, YAML formatting or
   Decimal spelling, and it is re-verified on every load from the database.
3. PostgreSQL triggers (migration 0001) enforce immutability:
   * content rows can be inserted only while their release is `draft`; they can never be
     updated, deleted or truncated;
   * release identity columns never change;
   * status moves only `draft → active | retired` and `active → retired`;
   * releases are never deleted;
   * at most one release is `active` (partial unique index);
   * an `active` release must have an approver different from its importer (CHECK).
4. The bundle JSON Schema is **generated** from the Pydantic models and committed. CI
   fails if they drift (`som-kb schema --check`).
5. Migration 0001 holds the table DDL **frozen** as SQL text. Tests assert it still
   equals what the models generate, offline and against a live database.

## Consequences

* Storage grows linearly with the number of releases. That is acceptable: KB releases are
  infrequent and small compared with the audit data.
* Fixing a KB error means a new release, never an edit. This is intentional.
