# OWASP ASVS Level 2 — self-assessment (chapter level)

Status of this document: developer self-assessment at chapter level, mapped to the ASVS 5.0
chapter structure. TODO(security-review): an independent tester must verify each Level 2
requirement individually before go-live. ✔ addressed · ◐ partly · ✖ open · n/a not applicable.

| Chapter | Status | How it is addressed | Evidence / gaps |
|---|---|---|---|
| Encoding and sanitisation | ✔ | React escaping; no HTML from data; JSON only; SQL via SQLAlchemy bound parameters; ECL input restricted to SCTIDs | `terminology.is_sctid`, ESLint bans |
| Validation and business logic | ✔ | Pydantic models with bounds on every input; idempotency keys required on POSTs; override reasons from configuration; four-eyes KB activation | Schemathesis fuzzing; `unit/test_api` |
| Web frontend security | ✔ | Strict CSP (no inline script, `frame-ancestors` per EHR), HSTS, nosniff, Referrer-Policy no-referrer, COOP/CORP, no third-party scripts | `infra/docker/nginx/default.conf.template` |
| API and web service | ✔ | Versioned routes; RFC 9457 errors without internals; problem+json on every error; no CORS (same origin) | `contract/test_openapi_fuzz` |
| File handling | ✔ | Only KB bundle upload (admin): size-limited, schema-validated, checksum-verified; no files served from user input | `routes_admin`, KB loader |
| Authentication | ◐ | Delegated to Keycloak / EHR auth (OIDC, SMART). No local passwords | Keycloak hardening (MFA, lockout) is a deployment decision |
| Session management | ✔ | No server sessions; short-lived access tokens; refresh in the tab only; sessionStorage, not localStorage | ADR-0014 |
| Authorisation | ✔ | RBAC + ABAC (tenant, facility, care team); RLS second boundary; deny by default | `test_abac_matrix`, RLS tests |
| Self-contained tokens | ✔ | Signature, issuer, audience, expiry verified; algorithm allow-list (no `none`, no HS*) | `unit/test_auth` |
| OAuth and OIDC | ✔ | Authorization code + PKCE S256 only; state single-use; exact redirect URI | `smart.test.ts`, e2e |
| Cryptography | ✔ | HMAC-SHA256 pseudonymisation with a KMS-held key; SHA-256 chains; no custom crypto; KMS for data at rest | `hashing.py`, Terraform |
| Secure communication | ◐ | TLS 1.3 at the ingress; RDS `force_ssl` with TLS 1.3 minimum; Redis TLS | In-cluster pod-to-pod mTLS (service mesh) not yet decided |
| Configuration | ✔ | Production interlocks refuse synthetic KB, default secrets, facility-only ABAC; non-root read-only containers; dependency pinning; SBOM; Trivy | `config.assert_safe_for_environment`, CI |
| Data protection | ✔ | Data minimisation (only fields the checks need); pseudonymised telemetry; no PHI in caches' keys; retention policy drafted | `docs/compliance/data-retention.md` (purge job open) |
| Secure coding and architecture | ✔ | Threat model; deterministic core; typed code (mypy --strict); Bandit; dependency review | `docs/security/threat-model-stride.md` |
| Security logging and error handling | ✔ | Structured logs without PHI; audit chains for reads and actions; alerting on safety states; generic 500 bodies | `test_errors_http`, alert rules |
| WebRTC | n/a | Not used | — |
