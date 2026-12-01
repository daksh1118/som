# Load test report

**Status: the target (p95 ≤ 300 ms, p99 ≤ 600 ms at 200 req/s per pod) is NOT yet
demonstrated.** No run so far used representative hardware. The authoritative run is the staging
Job (`tests/load/k8s-job.yaml`) on the production node type with PostgreSQL/PgBouncer, Redis and
a FHIR server. That needs the cluster, which waits on the cloud and region decisions.

## Method

* k6 open model (`constant-arrival-rate`): requests keep arriving at the target rate when the
  service slows, so latency under overload is measured honestly. Thresholds fail the run:
  `http_req_duration{endpoint:check}` p95 < 300 ms and p99 < 600 ms, errors < 0.1 %, and
  `som_incomplete_claimed_safe == 0` (no "no problems" on an incomplete check, under load).
* Workload: a synthetic population (`tests/load/population.py`, 500 patients, 3–20 medicines
  each, 0–3 conditions, labs), and 1–3 draft orders per check across all products. Synthea was
  not used: its RxNorm codes would not resolve against the synthetic KB and would skip most of
  the engine (decision with the licensed KB).
* The real API process (`services.agent_api.serve`, N uvicorn workers), PostgreSQL with RLS and
  sharded audit chains, Redis, and the FHIR fake as separate processes.
* Server-side latency from the `som_check_duration_seconds` histogram, per-step p95 from
  `som_workflow_step_duration_seconds`.

## Local results (Windows laptop, 12 logical CPUs; not representative)

The service, the embedded PostgreSQL (Windows build), the Python fakes and the load generator
all ran on one machine.

| Measurement | Result |
|---|---|
| CPU per check, in-process, no network (profiled) | ≈ 17 ms (FHIR client ≈ 70 % of it) |
| Sequential check, end to end with PostgreSQL | median 254 ms (S3 FHIR fake 169 ms, S9 persist 43 ms, S6 rule evaluation 5.6 ms) |
| 10 concurrent checks | DB steps grow linearly with concurrency (S1 243 ms, S9 174 ms): the embedded Windows PostgreSQL serialises |
| 10–50 req/s open model | p95 in seconds: saturated by the local database and fakes, not by service CPU |

These numbers say nothing about the target hardware. They did find real problems, fixed in this
phase (ADR-0015):

1. Audit appends serialised on one advisory lock per tenant, with an unindexed chain-head lookup.
   Statement timeouts at ~50 checks/s. Fixed: sharded chains (16 per tenant) + index; the
   append is now the transaction's last statement.
2. Connection budget: 4 workers × 30 connections exceeded `max_connections`. Fixed: per-process
   defaults 5 + 5, sizing rule in the Helm values, PgBouncer mode.
3. Pool saturation tripped the DB circuit breaker, which then skipped persistence for 5 s
   ("not recorded"). Fixed: only connectivity failures open the breaker.
4. Every new check did an idempotency lookup in the DB on a Redis miss. Removed: the unique
   constraint at persistence still guarantees replay / 409.
5. Harness: uvicorn workers outlived their supervisor on Windows (orphans skewed early runs).
   Fixed: process-tree kill.

## CI

The `load` job runs the same k6 script at a reduced rate (default 50 req/s, `workflow_dispatch`
input) on a shared 4-vCPU runner and publishes the JSON report as an artifact. It catches
regressions; it does not prove the per-pod target.

## Sizing assumption to verify in staging

≈ 15–25 ms CPU per check → 200 req/s needs 3–5 cores per pod: `workers: 4`, CPU request 3 and
limit 4 (`values.yaml`), `c7i.2xlarge` nodes (Terraform).

**FHIR batch fetch (implemented, off by default: `SOM_FHIR__BATCH`).** The patient read and the
six first search pages go in one FHIR `batch` request; later pages follow as GETs. In-process A/B
(same machine, interleaved, no network latency): S3 median 19.7 → 13.1 ms, whole check 45.0 →
39.7 ms. Over a network it also replaces 7 round trips with 1. Staging should measure both modes.
