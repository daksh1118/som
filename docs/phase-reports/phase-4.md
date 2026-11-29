# Phase 4 report: CDS Hooks, prioritisation/tiering, clinician actions, override analytics

Date: 2026-11-30 · Rule engine 0.3.0 · Check policy 0.3.0

## Built

| Area | Contents |
|---|---|
| S7 prioritisation (`rule_engine/prioritise.py`) | Final severity with policy modifiers (age ≥ 80, eGFR < 30), capped at major. Tiers interruptive / passive / info / suppressed. De-duplication groups with one primary per group. Problem-level `suppression_key` independent of order ids |
| Check policy 0.3.0 | `prioritisation` section: modifiers, interruptive rules, 30-day suppression window, 7 coded override reasons. S7 thresholds moved out of environment config so tiers are reproducible |
| CDS Hooks 2.0 (`agent_api/cds_hooks.py`) | Discovery; `order-select` (focus on selections) and `order-sign`; prefetch templates (complete prefetch → no FHIR reads, otherwise fall back to S3); EHR JWT verification per trusted issuer (aud, exp, jti); cards per ADR-0010; "unavailable" card instead of errors; `feedback` → clinician actions |
| Clinician actions | `POST /v1/findings/{id}/actions`: accept / override (coded reason, "other" needs a comment) / modify. Idempotency-Key, care-relationship check, audit entry (comment never audited or logged) |
| Analytics | `GET /v1/analytics/overrides`: shown, interruptive, override/accept/modify counts and override rate per rule (check + kind) and department, RLS-scoped |
| KB admin API | `GET/POST /v1/kb/releases`, `POST /v1/kb/releases/{id}/activate` (golden gate), through the new `som_kb_admin` DB role (ADR-0011) |
| Event worker (`services/event_worker`) | Event contracts, in-memory + aiokafka bus, idempotent consumer, cache invalidation, background recheck, notify only on new or worsened findings, outbox delivery loop, `python -m services.event_worker` |
| Migration 0003 | `finding.final_severity`, `finding.suppression_key` (+ index), departments, action CHECK constraints, `som_kb_admin` role |

## Test results (local, Windows, Python 3.12.13; PostgreSQL 16.2 embedded)

```
ruff / mypy --strict (123 files) / bandit     clean, 0 findings
pytest (with DB)                              577 passed, 2 skipped (pg_trgm parity; perf under coverage)
  integration                                 35 passed, 1 skipped
  CDS Hooks contract                          9 passed
  prioritisation (incl. Hypothesis)           17 passed
golden                                        120 passed
coverage                                      96.2 % total; rule_engine 99.47/95.83, normalizer 98.82/98.84;
                                              persistence 100 % (after enabling greenlet tracing)
rule evaluation, 30 meds                      p95 9–12 ms with 58 % background CPU load (budget 20 ms)
```

### Problems found and fixed

* **Privilege gap:** the KB admin endpoints would have run as the clinical DB role. They now
  use a separate `som_kb_admin` role, and the app role is proven unable to write the KB.
* **Analytics window:** the window was half-open at "now", which hid the latest events. It is now inclusive.
* **Coverage blind spot:** SQLAlchemy asyncio runs through greenlets, which coverage
  doesn't trace by default. It is enabled now, and earlier "untested" persistence code was actually tested.
* **Router type alias:** FastAPI couldn't resolve an annotation alias defined inside the
  router factory under `from __future__ import annotations`. `get_principal` moved to `deps.py`.

### Not verified here

* A real EHR / CDS Hooks sandbox, and a real Kafka/Redpanda broker (`KafkaBus` is untested here).
* The CI workflow itself, and the latency budget on an idle CI runner.

## Open TODO(clinical-review) items

1. **S7 rules:** is age ≥ 80 escalation right for C02/C05/C07, and eGFR < 30 for C02/C07?
   Is the cap at major right? Should a major finding among existing medicines (no draft)
   stay passive (currently yes) while contraindicated ones still interrupt?
2. **Override reason list** (7 codes) and the 30-day suppression window.
3. Do cards need a "suggested action" beyond the KB management note? The spec forbids
   autonomous changes, so no order-modifying suggestions are offered.
4. Should a CDS-Hooks-only deployment show the passive-summary info card at
   `order-sign`, or only at `order-select`?

## Decisions needed from you

1. **CDS client onboarding:** EHR issuers and JWKS URLs per tenant (`SOM_CDS__CLIENTS`),
   and the SMART app launch URL for card links.
2. **Department source** for analytics: the `department` token claim (implemented), or the
   HIS roster?
3. **Kafka/Redpanda hosting** and how FHIR Subscriptions are relayed onto the topics (HAPI
   rest-hook → relay service, or direct).
4. Still open: KB vendor, CDCI access, care-relationship source, retention period,
   registry/region, LLM model, KB overlays, fuzzy safety rules, Hindi fallback templates.

## Next: Phase 5

LLM gateway on a self-hosted vLLM: free-text/Hinglish order extraction (S2, doctor
confirmation required), candidate ranking restricted to KB-supplied ids (S4 step 4),
asynchronous explanations streamed over SSE (S8) with the output verifier and template
fallback, prompt-injection defences, and the 200+ case LLM evaluation set.
