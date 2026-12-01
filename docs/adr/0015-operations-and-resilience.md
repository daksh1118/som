# ADR-0015: Operations, resilience and deployment (Phase 8)

* Status: accepted
* Date: 2026-11-30

## Context

Phase 8 deploys the service (Kubernetes, Helm, Terraform), instruments it, and tests the
degradation matrix and the latency targets against real processes. The chaos and load tests
exposed failure modes that unit tests could not.

## Decisions

1. **Terminology service with cached maps (degradation row "terminology down").** SNOMED condition
   codes get their ancestors from a FHIR terminology server (`ValueSet/$expand`, ECL `>>code`)
   at S4. The ancestors become part of the engine input, so results stay reproducible from the
   input hash. A two-level cache (process + Redis) holds maps for `cache_ttl_s`. When the server
   is down, a cached map is used with a banner; with no map, matching is exact-only and
   C04/C06/C08 report PARTIAL. Not configured → exact matching, as before. Engine 0.5.0.
2. **Bounded dependencies on the synchronous path.** Every client has a timeout: DB connect 1 s and
   pool wait 1 s; Redis connect and command 200 ms, no retries. A circuit breaker for the DB and
   one for Redis skip calls for a few seconds after an outage, then allow one trial call. Only
   connectivity failures open the DB breaker: pool saturation is load, and shedding it would drop
   records. Found by chaos: a dead DB cost ~2 s per DB step (three per check); a dead Redis hung
   checks past 10 s.
3. **Readiness probe = KB loaded (`/health/ready?scope=pod`).** The specification's readiness
   (KB + FHIR + DB) stays the default response of `/health/ready` for monitoring and alerts. As
   a Kubernetes probe it would take every pod out of service during a FHIR outage, turning the
   designed degraded answer into a connection error at the EHR.
4. **Sharded audit hash chains.** One linear chain per tenant serialised every check of a hospital
   on one advisory lock. Each tenant now has N chains (`audit_chain_shards`, 16 in deployment);
   the shard is derived from the check id. Each chain is linear and verified independently;
   moving, editing or deleting an entry breaks its chain. The hash formula is unchanged
   (migration 0005; existing rows are shard 0). The append is the transaction's last statement.
5. **Multi-process server.** The check is CPU-bound in S6/S2 and the FHIR client; one event loop per
   CPU (`uvicorn --workers`, `services.agent_api.serve`), Prometheus multi-process collection,
   access logs off (paths can carry identifiers; request metrics use route templates).
6. **Event worker loads the KB like the API.** It previously never started the release watcher in
   database mode, so production rechecks would have failed with "KB not loaded". It now also
   serves health and metrics on an ops port.
7. **Deployment.** Helm chart with blue-green agent API, HPA, PDB, zone spread, default-deny
   NetworkPolicies, hardened pod security, External Secrets, migrations as a pre-upgrade hook and
   a `helm test` smoke test that fails on a synthetic KB. Terraform reference on AWS restricted
   to Indian regions. PgBouncer (transaction mode) is required at scale. asyncpg statement
   caches are disabled by `SOM_DATABASE__PGBOUNCER`.
8. **Observability without PHI.** Metric labels are closed vocabularies (check codes, statuses,
   steps, route templates, dependency names); the OTel collector and the log pipeline scrub
   attributes and drop identifier-like lines as defence in depth. Dashboards and alert rules
   are code, shipped by the chart.

9. **FHIR batch fetch (optional).** With `fhir.batch`, S3 sends one `batch` Bundle (patient +
   first search pages). Each entry keeps its own status, so per-source availability is unchanged;
   a transport failure of the batch is a whole-history outage, as before. Servers that reject
   batches (400/404/405/501) are detected once per process, which then uses single requests.
   Off by default; enabled per hospital after checking its FHIR server.

## Consequences

* The 200 req/s-per-pod target needs a staging run on reference hardware (load-test report).
* The terminology integration needs the Snowstorm deployment and SNOMED CT India extension licence.
* An outage window of the DB means unrecorded results (visible to clinicians and alerted).

## Addendum: optional dictation (2026-12-01)

`POST /v1/extract/medication-orders/audio` takes a raw audio body (webm/ogg/wav/mp3/m4a/flac, at most
`asr.max_audio_bytes`) and sends it to a self-hosted OpenAI-compatible transcription server
(`SOM_ASR__BASE_URL`, Whisper-class model). The transcript goes through the existing extraction path
(principle 2a) and is returned with the drafts so the doctor can correct it. Off by default: 503
`asr-unavailable`, so typing is always the fallback. Audio and transcripts are never stored or
logged. Production refuses an unnamed model. The model choice and an accuracy acceptance test on
Indian prescription speech are open decisions (hazard H-ASR-01).

The SMART app shows a record button only when `GET /v1/config/ui` reports `dictation: true` and the
browser can record (MediaRecorder, secure context). Recording stops by itself after 2 minutes; cancel or
leaving the screen discards the audio and releases the microphone. The transcript is put into the text
box for the doctor to correct, and the drafts still need explicit selection before they are added.
