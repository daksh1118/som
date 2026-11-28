# ADR-0002: One Python project (uv) for all backend services

* Status: accepted
* Date: 2026-11-28

## Context

The services share domain models (KB records, findings), config, logging and auth. Separate
packages would need version coordination for every change to a shared model.

## Decision

One `pyproject.toml` and `uv.lock` (exact pinned versions). Packages are `services.<name>`
and `knowledge_base`. One container image runs different entrypoints (agent-api,
event-worker, `som-kb`). The import boundaries are a convention for now and get enforced
with import-linter when Phase 2 adds the rule engine.

## Consequences

* Atomic changes across services, one lockfile, one SBOM.
* A dependency used only by one service still ships in every entrypoint's image. That is
  acceptable at this size and can be revisited in Phase 8.
