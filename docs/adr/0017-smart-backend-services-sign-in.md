# ADR-0017: SMART Backend Services sign-in to the FHIR server

* Status: accepted
* Date: 2026-12-01

## Context

The service reads patient records from the hospital's FHIR server without a user present. Examples
are background rechecks, the care-team access check and the outbox that writes DetectedIssue,
Provenance and AuditEvent. Until now it sent one fixed bearer token from configuration
(`TODO(phase-4)`). A long-lived token is hard to rotate, shared in plain form, and isn't what EHR
vendors expect from a backend client.

## Decision

1. **SMART App Launch 2.x "Backend Services"** (OAuth 2.0 client credentials with a signed JWT
   assertion, `private_key_jwt`). The hospital registers our client id and public JWK Set
   (`som-smart jwks`). We keep the private key (RS384 with RSA ≥ 2048 bits, or ES384 with P-384) in the
   secret store (`SOM_FHIR__SMART__PRIVATE_KEY`).
2. **Token endpoint:** `fhir.smart.token_url`, or discovered from
   `[base]/.well-known/smart-configuration`. Production refuses an http token endpoint (configured or
   discovered) and refuses `client_secret` (kept only for development identity servers).
3. **Assertions** carry `iss` = `sub` = client id, `aud` = token endpoint, a 5-minute `exp`, a random
   `jti`, and `kid` in the header so keys can be rotated.
4. **Tokens** are cached and renewed 60 s before expiry, one renewal at a time. If renewal fails
   while the current token is still valid, the current token is used
   (`som_smart_token_total{outcome="stale_reused"}`). On a FHIR 401, one new token is fetched and the
   request is retried once.
5. **Failure semantics:** a failed sign-in is a `FHIRUnavailableError`, so the check reports
   "patient history unavailable" like any other FHIR outage. It never runs on an empty history. The
   readiness probe reports FHIR down.
6. **Scopes:** SMART v2 system scopes for exactly what we read (`.rs`) and write (`.c`)
   (`DEFAULT_SMART_SCOPE`). TODO(decision): confirm per hospital; SMART v1 servers need
   `system/*.read`-style scopes.
7. The fixed `fhir.bearer_token` remains for development and for servers that only issue long-lived
   tokens. Setting both is refused.

## Consequences

* Each hospital needs a client registration. The hospital IT team does it once, using our JWK Set.
* Key rotation: generate a new key, publish both public keys, switch `key_id` and the secret, then
  remove the old public key.
* The terminology server still uses its own bearer token (it is usually a separate service).
