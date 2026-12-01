# Operations runbook

Principle: the service is advisory and **never blocks prescribing**. During any incident the EHR
keeps working. Clinicians see "check incomplete" or "Medication safety check unavailable" instead
of results, so the priority is restoring correct checks, not EHR availability.

Dashboards: Grafana "SOM Polypharmacy — service overview". Alerts: `files/prometheus-rules.yaml`.

## Deploy (blue-green)

1. `helm upgrade som infra/helm/som-polypharmacy -f values-<env>.yaml --set agentApi.colors.<idle>.enabled=true --set agentApi.colors.<idle>.tag=<new>`
   Migrations run first (pre-upgrade hook). They must be additive while both colours run.
2. `helm test som` (liveness, KB loaded, KB not synthetic) and spot checks through the
   `som-…-api-preview` Service (port-forward; not exposed by the ingress).
3. Switch: `--set agentApi.activeColor=<idle>`. Watch latency p95/p99, 5xx, NOT_PERFORMED ratio
   for 15 min.
4. Rollback: set `activeColor` back. Disable the old colour only after a stable day.

## Alerts

### latency
p95 > 300 ms or p99 > 600 ms. Check "Workflow step p95": S3 (FHIR) slow → hospital FHIR server;
S3 slow with many FHIR requests → consider `SOM_FHIR__BATCH=true` (verify the server accepts
batches first); S9 slow → database (pool saturation: `som_degradations_total{dependency="db",mode="pool_saturated"}`,
audit lock waits: raise `SOM_DATABASE__AUDIT_CHAIN_SHARDS`); S6 slow → CPU (HPA at max? raise
`maxReplicas` or node count).

### errors
5xx burn rate. 503 with "Medication safety check unavailable" → see kb-not-loaded. 500s are bugs:
check the logs by `event` and roll back the colour.

### kb-not-loaded
`som_kb_loaded == 0`. Pods answer 503 and pod readiness fails. Causes: no active release
(retired without replacement), DB unreachable at start-up, checksum failure on load (tampering →
security incident). Check `/health/ready` components and `kb.poll_failed` logs. Activating a
release needs a pharmacist and a passing golden suite. Do not bypass.

### synthetic-kb
The synthetic KB is loaded in production: treat as a **clinical safety incident**. Production
settings refuse it, so this means a misconfiguration got past the interlocks. Scale to zero,
inform the clinical safety officer, investigate.

### db-down
Results are not recorded (`persisted=false`, banner shown to clinicians). Clinicians still get
checks. Restore the DB or PgBouncer. The breaker retries every `breaker_reset_s` automatically.
Record the outage window: results in it can't be retrieved or audited later.

### not-performed
Many checks NOT_PERFORMED. Usually labs or conditions missing from FHIR, or a partial FHIR outage.
Check the dashboard per check code and `som_degradations_total`.

### fhir-down
Drafts-only checks with the banner "Patient history unavailable". Contact the FHIR server owner.
Nothing to fail over on our side.

### terminology-down
Cached SNOMED maps are in use (banner). If the cache is cold, C04/C06/C08 are PARTIAL. Restore
Snowstorm. Maps refresh by themselves.

### redis-down
Cache bypassed: higher FHIR load and latency, idempotency via the DB. Restore Redis.

### llm-down
Explanations are template fallbacks (labelled "Standard explanation"); extraction is rule-based.
No clinical impact on findings.

### verifier
Many LLM explanations are rejected by the verifier: model drift or a prompt regression. Templates
are served meanwhile. Compare the model version; roll back the LLM deployment.

### recheck-lag
Background rechecks are late (> 10 s). Check Kafka consumer lag and event-worker replicas.

## Retention purge

CronJob `…-retention`, off by default. Before enabling `retention.execute`: run with
`execute: false` and check the logged counts against expectations. Each executed batch writes a
`retention.purged` event to the audit chain. A failed run is safe to repeat (batches commit
independently, oldest first). A legal hold means `retention.enabled: false` until it ends.

## Patient access and erasure requests

Only on a written instruction from the hospital (Data Fiduciary), with its ticket reference.

* Access: `python -m services.ops.retention --tenants <t> --export-patient Patient/<id> --out <file>`
  (identifiable data: transfer it to the hospital over its secure channel, then delete the file).
* Erasure: the same with `--erase-patient Patient/<id>`: first without `--execute` (counts), then
  with it. Both are recorded in the audit chain under the patient's pseudonym.
* To find a patient's audit entries in an investigation, compute `audit.patient_pseudonym(ref)` with
  the production key and search `event_json->>'patient'`.

## Security incidents and personal-data breaches

1. Contain (scale down or isolate with a NetworkPolicy), preserve evidence (audit chains, logs).
2. Verify the audit chains: `som-kb` / `audit.verify_chain` per tenant.
3. Inform the hospital (Data Fiduciary) immediately; it notifies the Data Protection Board and
   affected patients (`docs/compliance/dpdp-data-processing.md`). Contacts: TODO(decision).
