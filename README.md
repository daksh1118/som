# SOM Polypharmacy Safety Agent

> **Clinical decision support for qualified clinicians only.** This service identifies
> *potential* medication-related problems and presents them, with source and rationale,
> for clinician review. It does not diagnose, prescribe, change prescriptions, block
> prescribing, or replace clinical judgement. See [docs/intended-use.md](docs/intended-use.md).

> **The bundled knowledge base is `SYNTHETIC — NOT FOR CLINICAL USE`.** It exists only to
> exercise code paths. Licensed clinical content is never committed to this repository.

## Status

| Phase | Scope | State |
|---|---|---|
| 1 | Repo scaffold, CI, common libs, KB schema, synthetic fixtures, release loader | **done** |
| 2 | Normaliser + rule engine (C01, C02, C03, C05, C07) + golden/property tests | **done** |
| 3 | FHIR context, reconciliation, `/v1/checks`, persistence, audit chain | **done** |
| 4 | CDS Hooks, prioritisation/tiering, clinician actions, override analytics | **done** |
| 5 | LLM gateway | **done** |
| 6 | C04, C06, C08–C14 | **done** |
| 7 | React SMART app | **done** |
| 8 | K8s/Helm/Terraform, observability, load + chaos, compliance docs | **done** (load target not yet demonstrated on reference hardware) |

## Quick start (development)

```bash
uv sync                                   # Python 3.12, exact versions from uv.lock
uv run som-kb validate knowledge_base/fixtures/synthetic_v1
uv run pytest                             # unit + property + golden tests
uv run pytest -m perf -p no:cov -s        # latency budgets (uninstrumented)
uv run ruff check . && uv run mypy .

# Integration tests against PostgreSQL 16
docker compose -f infra/docker/docker-compose.dev.yml up -d postgres
export SOM_TEST_DATABASE_URL=postgresql+asyncpg://som:som@localhost:5432/som
uv run alembic upgrade head
uv run pytest -m integration

# Run the API (KB from the synthetic fixture; needs PostgreSQL, Redis and a FHIR server)
SOM_KB__SOURCE=directory uv run uvicorn services.agent_api.app:create_app --factory
# Production-style server (N uvicorn workers; Prometheus multi-process)
SOM_SERVER_WORKERS=4 PROMETHEUS_MULTIPROC_DIR=/tmp/prom uv run python -m services.agent_api.serve
# Event worker (Kafka/Redpanda); health + metrics on :9100
SOM_KAFKA_BOOTSTRAP=localhost:9092 SOM_WORKER_TENANTS=t1 uv run python -m services.event_worker

# Chaos (real processes killed), fuzzing, load
uv run pytest -m chaos -p no:cov
uv run pytest tests/contract/test_openapi_fuzz.py
uv run python -m tests.load.run_local --rate 50 --duration 60 --db-url <postgres admin url> [--k6 path/to/k6]
```

## Deployment and operations

Helm chart `infra/helm/som-polypharmacy` (blue-green, HPA, PDB, NetworkPolicies, External
Secrets, dashboards and alerts) · Terraform `infra/terraform` (AWS, Indian regions only) ·
runbook `docs/operations/runbook.md` · architecture `docs/architecture.md` · ADR-0015.

Compliance: `docs/srs.md`, `docs/risk/hazard-log.md`, `docs/traceability.md`,
`docs/security/`, `docs/compliance/`, `docs/regulatory/cdsco-classification.md`.

## Web app (SMART on FHIR)

```bash
cd web && npm ci && npm run dev:demo     # synthetic demo, no EHR needed; see web/README.md
npm run e2e                              # Playwright: SMART launch → real API (PW_CHANNEL=msedge locally)
```

## Layout

See the specification's repository structure; each `services/*` package is importable as
`services.<name>`, and the knowledge base as `knowledge_base`.

## Knowledge-base release lifecycle

```
bundle on disk ──validate──▶ import (draft, checksummed) ──gates + pharmacist approval──▶ active ──▶ retired
```

* Releases are immutable once imported. PostgreSQL triggers reject changes to content rows
  and to the checksum.
* The checksum is SHA-256 over the canonical JSON of the bundle, and it is re-verified on every load.
* At most one release is `active`. Agent pods poll for activation and hot-swap the
  in-memory index atomically.
* Activation needs a user with the `pharmacist` role who is not the importer, and the
  golden clinical suite (`tests/golden`, ≥ 20 cases per implemented check) has to pass
  against the candidate release.
