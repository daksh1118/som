# Threat model (STRIDE)

Scope: agent API, event worker, SMART web app, their data stores and integrations (see
`docs/architecture.md`). Assets: patient data (PHI) read from FHIR; check results, findings,
clinician actions; KB releases (clinical content); audit chains; credentials and keys.
Trust boundaries: internet ↔ ingress; EHR ↔ CDS Hooks; browser ↔ app origin; cluster ↔ managed
services; cluster ↔ hospital FHIR / auth / terminology servers; tenant ↔ tenant.

Status: implemented (✔), partial (◐), open (✖). TODO(security-review): independent review and a
penetration test before go-live.

| # | STRIDE | Threat | Controls | Status | Evidence |
|---|---|---|---|---|---|
| T1 | Spoofing | Forged or replayed bearer tokens | RS256/PS256/ES256 verified against issuer JWKS; `iss`/`aud`/`exp`/`iat`/`sub` required; leeway ≤ 30 s | ✔ | `unit/test_auth` |
| T2 | Spoofing | Rogue CDS Hooks client | Per-client JWT verification against registered JWKS; tenant bound to the client | ✔ | `contract/test_cds_hooks` |
| T3 | Spoofing | Authorization-code interception in the SMART launch | PKCE S256 required (launch refused otherwise); single-use `state` with 10-min TTL; redirect URI fixed | ✔ | `web/src/auth/smart.test.ts`, e2e forged-state test |
| T4 | Tampering | KB content changed after approval | Immutability triggers; checksum verified on every load; four-eyes activation | ✔ | H-KB-01, `integration/test_kb_repository_pg` |
| T5 | Tampering | Audit trail edited or entries moved/deleted | Append-only triggers; per-(tenant, shard) hash chains; verification detects edits and moves | ✔ | `test_tampering_breaks_chain`, `test_sharded_chains_verify_and_detect_tampering` |
| T6 | Tampering | Prompt injection via free text changes clinical output | Free text is data; LLM output is schema-constrained and verified against KB facts; the rule engine is the only source of findings | ✔ | `llm_eval/test_hallucination`, ADR-0012 |
| T7 | Repudiation | Clinician denies an override | Actions bound to the token subject; audited in the hash chain with time and reason | ✔ | `integration/test_phase4_pg` |
| T8 | Information disclosure | PHI in logs, traces, metrics, errors | Pseudonymised identifiers; PHI filter; no exception messages in spans; closed-vocabulary metric labels; collector/Alloy scrubbing; problem+json without input echo | ✔ | `test_logs`, `test_tracing`, `test_metrics`, fuzz canary test |
| T9 | Information disclosure | Cross-tenant read | RLS (FORCE) with non-owner app role; tenant from the token | ✔ | `test_rls_isolates_tenants` |
| T10 | Information disclosure | Clinician reads a patient outside their care | CareTeam ABAC; unverifiable → drafts-only (no stored data read); stored reads fail closed | ✔ | `test_reader_needs_care_relationship`, timeline tests |
| T11 | Information disclosure | PHI sent to an external LLM | Self-hosted LLM only; NetworkPolicy egress allow-list; no PHI in prompts beyond the finding facts | ◐ | Model and hosting not yet chosen |
| T12 | Information disclosure | Token theft via XSS in the web app | React escaping; lint bans `dangerouslySetInnerHTML`/`localStorage`; strict CSP (no inline script); tab-scoped tokens | ✔ | ESLint config, nginx CSP, ADR-0014 |
| T13 | Information disclosure | Data leaves India | Region validation in Terraform; in-cluster observability | ✔ | `infra/terraform/variables.tf` |
| T14 | Denial of service | Request floods | Ingress rate limit; body size limit; HPA; bounded work per request (max drafts, budgets) | ◐ | Helm ingress annotations; EHR gateways may need allowlisting |
| T15 | Denial of service | Slow or partitioned dependency stalls the check path | Timeouts on every client; S3 budget; DB and Redis circuit breakers; pod-scope readiness | ✔ | chaos suite, `unit/test_breaker` |
| T16 | Denial of service | One tenant's load serialises on the audit lock | Sharded audit chains (16 per tenant) | ✔ | ADR-0015, load test finding |
| T17 | Elevation of privilege | Admin reads clinical data | Admin/auditor roles have no clinical access; KB writes need a separate DB role (som_kb_admin) | ✔ | `test_abac_matrix`, migration 0003 |
| T18 | Elevation of privilege | Container escape / lateral movement | Non-root, read-only rootfs, no capabilities, seccomp; default-deny NetworkPolicies; no service-account token mounted | ✔ | Helm templates, Trivy config scan |
| T19 | Elevation of privilege | Supply-chain compromise | Locked dependencies (uv.lock, package-lock, exact pins); SBOMs; Trivy image scans; signed images (cosign) | ◐ | Signing waits for the registry decision |

## Residual risks and actions

1. Image signing and admission verification (T19) once the registry is chosen.
2. LLM hosting review (T11): the network path, model provenance and prompt logging policy.
3. WAF and EHR-specific rate limits in front of the ingress (T14).
4. Penetration test and ASVS L2 verification by an independent tester (`docs/security/asvs-l2-checklist.md`).
