# Architecture (C4)

Status: Phase 8. Decisions are recorded in `docs/adr/`. Diagrams use Mermaid's C4 notation.

## 1. System context

```mermaid
C4Context
  title System context — SOM Polypharmacy Safety Agent
  Person(doctor, "Doctor", "Prescribes in an Indian hospital / OPD")
  Person(pharm, "Clinical pharmacist", "Reviews alerts; approves KB releases")
  Person(admin, "Admin / auditor", "Imports KB releases; reads analytics and audit")
  System(som, "SOM Polypharmacy Safety Agent", "Finds potential medication-related problems for clinician review; never blocks prescribing")
  System_Ext(ehr, "EHR / HIS", "Order entry; CDS Hooks client; SMART launch")
  System_Ext(fhir, "Hospital FHIR R4 server", "Medications, allergies, conditions, labs, CareTeam")
  System_Ext(idp, "Keycloak / EHR auth server", "OIDC, SMART v2 tokens")
  System_Ext(term, "Terminology server (Snowstorm)", "SNOMED CT + India extension")
  System_Ext(kbsrc, "Licensed KB source", "Interactions, rules (vendor TBD)")
  System_Ext(abdm, "ABDM network (via the hospital HIU)", "Consented external records, stored in the hospital FHIR server")
  Rel(doctor, ehr, "Prescribes in")
  Rel(ehr, som, "CDS Hooks order-select / order-sign", "HTTPS, JWT")
  Rel(doctor, som, "SMART app: alerts, overrides, timeline", "HTTPS")
  Rel(som, fhir, "Reads patient context", "FHIR REST, TLS")
  Rel(som, term, "SNOMED ancestors ($expand)", "FHIR, TLS")
  Rel(som, idp, "Verifies tokens (JWKS)")
  Rel(admin, som, "KB import, analytics")
  Rel(pharm, som, "Approves KB activation")
  Rel(kbsrc, som, "Release bundles (offline import)")
  Rel(abdm, fhir, "Consented records (hospital HIU)")
```

## 2. Containers

```mermaid
C4Container
  title Containers — one Kubernetes namespace per environment, Indian region
  Person(doctor, "Doctor")
  System_Ext(ehr, "EHR (CDS Hooks client)")
  System_Ext(fhir, "Hospital FHIR server")
  System_Boundary(som, "SOM Polypharmacy") {
    Container(web, "SMART web app", "React 19, nginx-unprivileged", "Prescription panel, alert detail, override, timeline, KB manager, analytics")
    Container(api, "Agent API", "Python 3.12, FastAPI, uvicorn workers", "Workflow S1–S10, rule engine (C01–C14), CDS Hooks, /v1 API")
    Container(worker, "Event worker", "Python, aiokafka", "Background rechecks on FHIR events; FHIR outbox delivery")
    Container(llm, "LLM gateway target", "Self-hosted vLLM (open-weight)", "Extraction, ranking, explanations — verified; never on the sync path")
    ContainerDb(pg, "PostgreSQL 16", "RDS + PgBouncer", "KB releases (immutable), check runs, findings, actions, audit hash chains (RLS)")
    ContainerDb(redis, "Redis 7", "ElastiCache, TLS", "Context cache, idempotency, terminology maps (pseudonymised keys)")
    ContainerQueue(kafka, "Kafka", "MSK / Strimzi (TBD)", "FHIR subscription events, check-completed")
  }
  Rel(doctor, web, "Uses", "HTTPS (same origin)")
  Rel(web, api, "/v1 (bearer token)", "HTTPS")
  Rel(ehr, api, "CDS Hooks", "HTTPS + JWT")
  Rel(api, pg, "SQL (RLS, som_app role)", "TLS")
  Rel(api, redis, "Cache", "TLS")
  Rel(api, fhir, "Context fetch (S3)", "TLS")
  Rel(api, llm, "Explanations / extraction (async)", "HTTP, in-cluster")
  Rel(worker, kafka, "Consumes / publishes")
  Rel(worker, pg, "SQL")
  Rel(worker, fhir, "Context + outbox (DetectedIssue, AuditEvent)")
```

## 3. Components of the agent API

```mermaid
C4Component
  title Agent API — synchronous check path (S1–S7, S9) and S8/S10
  Container_Boundary(api, "Agent API") {
    Component(routes, "Routes", "FastAPI", "/v1/checks, CDS Hooks, actions, KB admin, UI config, timeline")
    Component(wf, "CheckWorkflow", "state machine", "S1 idempotency → S2 parse → S3 context → S4 normalise/terminology → S5 reconcile → S6 evaluate → S7 prioritise → S9 respond/persist")
    Component(norm, "Normaliser", "pure", "Brand → ingredients, FDC split, UCUM")
    Component(ctx, "Context service", "httpx", "FHIR fetch with budget; per-source availability; cache")
    Component(term, "Terminology service", "httpx", "SNOMED ancestors; cached maps; degrades visibly")
    Component(engine, "Rule engine", "pure functions", "C01–C14 over an immutable input; every check reports status + reasons")
    Component(prio, "Prioritiser", "pure", "Tiers, suppression after override")
    Component(llmgw, "LLM gateway", "verifier + templates", "S8 explanations, extraction, ranking")
    Component(persist, "Persistence + audit", "SQLAlchemy async", "Check run, findings, outbox, sharded hash-chained audit")
    Component(breakers, "Circuit breakers", "", "DB and Redis: fail fast during outages")
  }
  Rel(routes, wf, "run()")
  Rel(wf, ctx, "S3")
  Rel(wf, term, "S4")
  Rel(wf, norm, "S2/S4")
  Rel(wf, engine, "S6")
  Rel(wf, prio, "S7")
  Rel(wf, persist, "S9")
  Rel(routes, llmgw, "S8 (SSE)")
  Rel(persist, breakers, "guarded by")
```

## 4. Deployment

* **Cluster:** EKS in `ap-south-1` (Terraform, `infra/terraform`); private subnets; nodes IMDSv2-only.
* **Workloads:** Helm chart `infra/helm/som-polypharmacy`. Agent API blue/green (two Deployments,
  Service selects `activeColor`), HPA on CPU, PDBs, zone spread. Event worker with HPA and PDB.
  Web app on nginx-unprivileged with a strict CSP.
* **Probes:** liveness `/health/live`. Readiness `/health/ready?scope=pod` (KB loaded): a pod with
  a KB can always answer, if needed in degraded form. Full readiness (KB + FHIR + DB) is monitored
  and alerted on, not used as a probe (ADR-0015).
* **Security:** default-deny NetworkPolicies with an egress allow-list; non-root, read-only root
  filesystem, all capabilities dropped, seccomp RuntimeDefault; secrets only via External Secrets
  from Secrets Manager (KMS).
* **Observability:** Prometheus `/metrics` (in-cluster), OTLP traces → collector → Tempo, JSON logs
  → Alloy → Loki, Grafana dashboards and alert rules shipped with the chart. No PHI in any of them.

## 5. Degradation (graceful-degradation matrix)

| Dependency down | Behaviour | Where | Verified by |
|---|---|---|---|
| FHIR | Drafts only; banner "Patient history unavailable"; C03 NOT_PERFORMED; within the S3 budget | `context/service.py`, workflow | `chaos/test_killed_services::test_fhir_killed` |
| Terminology | Cached SNOMED maps + banner; no map → exact match, C04/C06/C08 PARTIAL | `context/terminology.py` | `::test_terminology_killed`, `unit/test_terminology` |
| LLM | Template explanations; rule-based extraction | `llm_gateway` | `::test_llm_killed`, `unit/test_llm_gateway` |
| Redis | Cache bypassed (bounded timeouts + breaker) | `context/cache.py` | `::test_redis_killed`, `unit/test_breaker` |
| PostgreSQL | Result returned, `persisted=false` + banner; breaker skips the DB | workflow `_persist` | `::test_baseline_all_up_db_down`, `unit/test_breaker` |
| KB not loaded | 503 "Medication safety check unavailable"; pod readiness fails | registry | `::test_kb_not_loaded` |

In every row, `may_state_no_problems` is false and prescribing is never blocked.
