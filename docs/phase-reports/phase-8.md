# Phase 8 report: deployment, observability, load and chaos tests, compliance

Date: 2026-11-30 · Rule engine 0.5.0 · Web app 0.8.0 · Helm chart 0.8.0 · Synthetic KB 0.1.0-synthetic

## Built

**Degradation matrix, all rows now real** (ADR-0015)

* Terminology service (Snowstorm-style `ValueSet/$expand`, ECL `>>code`) for SNOMED subsumption
  in C04/C06/C08, with process + Redis cached maps. When it is down, cached maps are used with a
  banner. With no map, matching is exact and those checks report PARTIAL. Ancestors are part of
  the engine input, so results stay reproducible. Engine 0.5.0.
* Process-level chaos suite: the real API process, configured only by environment, against
  separate FHIR, terminology, LLM, Redis and identity processes that are SIGKILLed mid-run and
  restarted. Rows: terminology, FHIR, LLM, Redis, DB down, KB not loaded.

**Resilience fixes the chaos and load tests forced**

| Found | Fix |
|---|---|
| A dead DB cost ~2 s per DB step (3 per check); a partition would cost 60 s each (asyncpg default) | Connect and pool timeouts of 1 s; DB circuit breaker |
| A dead Redis hung checks past 10 s | 200 ms timeouts, no retries, Redis breaker; cache invalidation failures no longer abort worker rechecks |
| Redis holding an idempotency key while the DB is down → 500 | Degrades: recompute |
| The event worker never loaded the KB in database mode: every production recheck would fail | Shared `start_kb`; worker health and metrics endpoint |
| Readiness tied to FHIR would remove every pod during a FHIR outage (EHR gets connection errors instead of the drafts-only answer) | Kubernetes probe uses `/health/ready?scope=pod` (KB loaded); full readiness is monitored |
| Per-tenant audit lock + unindexed chain head capped a hospital near 50 checks/s (statement timeouts) | Sharded audit chains (16 per tenant) + index (migration 0005); append last in the transaction |
| Pool saturation opened the DB breaker and dropped records | Only connectivity failures open it |
| 4 workers × 30 connections exceeded `max_connections` | Per-process pool 5 + 5, sizing rule, PgBouncer mode |
| A DB idempotency lookup on every new check | Removed; the unique constraint still guarantees replay / 409 (new integration test) |

**Deployment**

* Images: backend (non-root, no synthetic fixture shipped, healthcheck), web (nginx-unprivileged,
  strict CSP with per-deployment connect/frame origins, no query strings in access logs).
* Helm chart: blue-green agent API (preview Service), HPA, PDB, zone spread, startup/liveness/
  readiness probes, default-deny NetworkPolicies with an egress allow-list, hardened pod security,
  External Secrets, migrations hook, ServiceMonitor, PrometheusRule, Grafana dashboards, and a
  `helm test` smoke test that fails on a synthetic KB.
* Terraform (AWS reference, regions restricted to ap-south-1/2): VPC with endpoints and flow logs,
  EKS (private, KMS, IMDSv2), RDS PostgreSQL 16 (Multi-AZ, KMS, TLS 1.3, PITR, AWS Backup),
  ElastiCache Redis (TLS, AUTH, KMS), ECR (immutable, scan), Secrets Manager shells, WORM audit
  archive (S3 Object Lock).
* `python -m services.agent_api.serve`: multi-worker uvicorn, access logs off, Prometheus
  multi-process.

**Observability**: Prometheus metrics (latency histograms bracketing the SLOs, per-step,
per-check outcome, degradations, explanations by source, recheck lag, KB state), closed label
sets only. 19 alert rules (SLO, burn rate, safety, dependencies). Generated dashboard. OTel
collector and Alloy configs with PHI scrubbing.

**Tests added**: Schemathesis fuzzing of every operation; Playwright end-to-end in a real browser
(SMART EHR launch with PKCE against a fake authorization server → real API → rendered results;
axe including colour contrast; 320 px reflow; forged state; persisted override); k6 scenario +
Python open-model generator + runner; synthetic load population.

**Compliance documents**: SRS, architecture (C4), STRIDE threat model, ASVS L2 self-assessment,
DPDP data-processing notes, ABDM consent note, data-retention policy, CDSCO classification note,
operations runbook, load-test report, ADR-0015; hazard log (H-OPS-01..08), traceability and
assumptions (A16–A18) updated.

## Test results (local, Windows; Python 3.12.13, Node 22.16, PostgreSQL 16.2 embedded)

```
backend  ruff / mypy --strict (173 files) / bandit        clean, 0 findings
backend  pytest (with DB, excluding chaos)                906 passed, 3 skipped; coverage 98 %
         per-package gate                                 rule_engine 99.7 / 96.7, normalizer 98.8 / 98.8
backend  chaos (real processes killed)                    6 passed
backend  Schemathesis (100 examples per operation)        no 5xx except documented 503; all errors problem+json
web      eslint / tsc strict                              clean
web      vitest                                           71 passed; 96.7 % lines, 84.5 % branches
web      Playwright e2e (Edge)                            5 passed (incl. axe with real colour contrast)
drift    OpenAPI, UI fixtures, dashboards, KB schema      in sync
```

### Not verified / failing locally

* **Latency target (p95 ≤ 300 ms, p99 ≤ 600 ms at 200 req/s per pod): not demonstrated.** Local
  runs saturate on the embedded Windows PostgreSQL and the Python fakes, not on service CPU
  (≈ 17 ms CPU per check in-process). See `docs/performance/load-test-report.md`. The
  authoritative run is the staging k6 Job; CI runs the same script at a reduced rate.
* **Rule-evaluation budget test (≤ 20 ms, 30 medicines) failed locally**: 26–41 ms with the
  machine at ~68 % CPU from other processes. The same code measured 12.7 ms in Phase 7, and an
  interleaved A/B of this phase's only engine change shows no measurable cost (30.3 vs 30.8 ms).
  CI runs it on a quiet runner; I did not loosen the budget.
* Helm, Terraform and kubeconform were not run locally (no binaries; running a downloaded k6
  binary was refused by the permission system). Templates were checked structurally and
  Terraform was hand-formatted; the CI `infra` job runs `helm lint/template`, kubeconform,
  `terraform fmt -check`/`validate` and Trivy config. **The first CI run may surface fixes.**
* Container images were not built (no Docker daemon); CI builds, smoke-tests and scans them.
* Background recheck latency (≤ 10 s) and LLM explanation p95 (≤ 3 s) have metrics and alerts but
  no measurement: Kafka hosting and the LLM model are undecided.

## Open TODO(clinical-review) items

1. Risk evaluation in the hazard log (severity × probability, acceptability, residual risk) by
   the clinical safety officer; IEC 62304 software safety class (proposed B) confirmation.
2. Whether exact-only SNOMED matching (terminology down, no cache) is acceptable as PARTIAL or
   should be NOT_PERFORMED for C04.
3. The synthetic SNOMED codes used in the new golden cases (C04-022..024: 22298006 → 64572001)
   need terminology review.
4. Carried over: criteria content, golden case sign-off, usability evaluation, wording, tiers,
   override reasons, timeline grace display, C06/C10/C12/C13 semantics.

## Decisions needed from you

1. **Cloud and cluster:** confirm AWS `ap-south-1` (or Azure Central India / GCP `asia-south1`),
   the image registry (unblocks cosign signing and deploys), and a staging cluster for the
   authoritative load test.
2. **Terminology:** Snowstorm hosting and the SNOMED CT India extension licence.
3. **Kafka hosting** (MSK vs Strimzi) and KEDA lag-based scaling for the worker.
4. **PgBouncer** in-cluster vs a managed proxy (RDS Proxy does not support every asyncpg pattern; verify).
5. **Retention periods and erasure** (legal): the purge job and the crypto-shredding design are
   not implemented.
6. **ABDM tagging convention** with the hospital so expired-consent records can be excluded.
7. **Regulatory**: CDSCO class (analysis suggests B or C; plan for C) and QMS scope.
8. Still open: KB vendor, criteria workflow, care-relationship source, LLM model, KB overlays,
   EHR registration, identity/token audience, UI language, ASR.
9. **Validation study** (added after the report, see below): ethics approval, the reviewers, and
   confirmation that the export's de-identification standard is acceptable.

## Follow-up: validation-study export (added 2026-11-30)

`som-study export` reads stored check runs through RLS (auditor login) and writes `cases.jsonl`,
`review.csv` (one row per SOM finding: reviewer A, reviewer B, adjudication, minutes),
`missed.csv` (problems SOM missed) and `manifest.json`. `som-study score` computes PPV,
sensitivity, false alerts per patient, missed major problems, median review time and Cohen's
kappa. De-identification is allow-list only: keyed pseudonyms (key discarded by default), days
relative to the check, age capped at 90, codes and numbers only, no comments or clinician ids.
A cohort below 20 patients is refused. The canary test found a real leak during development:
C03 embeds the allergy record's FHIR id in `rule_ref` and `details`. Both are now scrubbed.
Tests: 6 unit, 1 integration.
