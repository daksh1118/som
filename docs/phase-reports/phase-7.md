# Phase 7 report: React SMART on FHIR app

Date: 2026-11-30 · Web app 0.7.0 · Rule engine 0.4.0 (unchanged) · Synthetic KB 0.1.0-synthetic

## Built

**Web app (`web/`)**: React 19 + TypeScript strict + Vite 7, TanStack Query 5, React Router 7,
React Aria Components. Design: ADR-0014.

| Screen | What it does |
|---|---|
| Prescription panel | Structured draft orders. Free text → extracted orders, each added only after explicit confirmation. Live, debounced checks. Ambiguous brands must be chosen from KB candidates before they are checked. Alerts by tier (high priority → for review → information → hidden after override). Check-by-check status with reasons. Server banners shown verbatim |
| Alert detail | Rule, source, KB release and checksum, engine version, severity with modifiers, evidence label per medicine, KB details. Streamed explanation (EN / हिन्दी / Hinglish), labelled AI-written-and-verified or template. Actions |
| Override dialog | Coded reasons from policy; "other" requires a comment; one idempotency key per dialog |
| Medication timeline | S5 labels with the dated prescriptions, dispenses (supply + grace) and statements behind them. Chart plus an equivalent accessible table |
| KB release manager | Releases with gate results; import (preview + server-side verification); activate (four-eyes shown, server-enforced; failed golden cases shown verbatim); retire with a consequence-stating confirmation |
| Override analytics | Date range, totals, per rule × department override rates |

**SMART launch** (`src/auth/smart.ts`): EHR and standalone launch, PKCE S256 only, single-use
state, token refresh, tab-scoped session. Written on WebCrypto instead of the SMART JS
client, which pulled ~400 extra packages into the runtime.

**Backend support:**

* `GET /v1/me`, `GET /v1/config/ui`.
* `GET /v1/patients/{id}/medication-timeline`: same code path as S5. Requires a verified care relationship (fail closed) and is audited.
* `POST /v1/kb/releases/{id}/retire`.
* Typed KB and analytics responses.
* `scripts/export_openapi.py` and `scripts/export_ui_fixtures.py`, both with `--check`. UI test fixtures are produced by the real workflow.

**CI:** new `web` job: API type drift, ESLint (strict type-checked + jsx-a11y strict),
`tsc`, Vitest with a coverage gate, production build with a check that no mock code is
shipped, `npm audit`, and a CycloneDX SBOM. The `lint` job also checks the OpenAPI
document and UI fixtures for drift.

## Test results (local, Windows; Node 22.16, Python 3.12.13, PostgreSQL 16.2 embedded)

```
backend  ruff / mypy --strict (152 files) / bandit        clean, 0 findings
backend  pytest (with DB)                                  837 passed, 3 skipped
backend  coverage                                          97.8 % total; rule_engine 99.64/96.43, normalizer 98.82/98.84
backend  rule evaluation, 30 meds, all 14 checks           median 12.7 ms; p95 16.5–18.5 ms (budget 20 ms)
web      eslint --max-warnings 0 / tsc strict              clean
web      vitest (RTL + MSW + axe-core)                     71 passed
web      coverage                                          96.7 % lines, 84.5 % branches, 88.0 % functions
web      axe-core                                          0 violations on all 6 screens + override dialog
web      npm audit (runtime)                               0 vulnerabilities
web      production bundle                                 143 kB gzip JS; no mock code (CI-checked)
```

The rule-evaluation p95 is higher than Phase 6's 11–13 ms. The engine is unchanged, and the
median matches Phase 6. The p95 varied between runs on a loaded laptop, so it stays within
budget, but with less headroom. Phase 8 load tests on reference hardware will settle this.

Colour contrast (computed, since jsdom has no layout): every text/background token pair is
≥ 4.5:1 in both themes, and most are ≥ 7:1. Timeline series colours were checked with the
palette validator (light and dark). Light-mode orange/aqua are below 3:1 against the
surface, so the chart relies on a legend, distinct mark shapes and the full data table.

### Problems found and fixed

* **Failed KB activation gates were not recorded.** The repository wrote the gate results,
  but the caller's transaction rolled them back together with the refused activation (API
  and CLI). They are now persisted in a separate transaction and shown in the release
  manager (integration test).
* **500 instead of 409** when retiring an already-retired release. A problem-details
  extension named `status` collided with the HTTP status member. Colliding extensions are
  now emitted as `ext_<name>` (unit test).
* Free-text extraction could have paired a dose with the default unit when the extracted
  unit wasn't recognised. A dose is now carried over only with a recognised unit.
* The clinical build initially still contained the demo mock (320 kB): the demo flag was
  read at runtime. It is now a compile-time constant, and CI checks the bundle.

### Not verified in this phase

* No browser-level end-to-end run against a live backend and EHR sandbox, and no visual
  review of the rendered screens in a real browser (tests run in jsdom). Planned for
  Phase 8 (Playwright + SMART sandbox).
* No manual screen-reader or zoom testing. Planned in docs/usability/alert-ui.md.

## Open TODO(clinical-review) items

1. **Usability:** the use specification and hazard-related use scenarios
   (docs/usability/alert-ui.md) need review, and formative sessions with 5–8 doctors on the
   demo build. The key question: does anyone read an incomplete check as "safe"?
2. **Wording:** headline, "Check incomplete … not evidence of safety", the unavailable
   notice, and the tier names ("High priority", "For review", "Information").
3. **Tier presentation:** should passive alerts be collapsed by default? Should information
   notes (polypharmacy) appear in the prescribing panel at all?
4. **Override reasons** and the "Modify order" action semantics (records intent only).
5. **Timeline:** whether to show the grace window explicitly. Today it appears as part of
   the dispense bar.
6. Carried over: criteria content, golden case sign-off, C06/C10/C12/C13 semantics (Phase 6).

## Decisions needed from you

1. **Identity integration:** the SMART access token must be accepted by the agent API. In
   Keycloak: add the agent API audience to the app's client scope, and map `fhirUser`,
   tenant, roles and department claims. Is Keycloak the EHR's SMART authorization server,
   or does each EHR bring its own (then we need token exchange)?
2. **EHR launch registration:** client id(s) per hospital/EHR, the launch and redirect URLs,
   and whether standalone launch (outside the EHR) is allowed.
3. **UI language:** UI chrome in English only, or also Hindi (and which other regional
   languages)? Explanations already support EN/HI/Hinglish.
4. **Hosting:** same-origin ingress for app + API (assumed); CSP origins for FHIR, the auth
   server and the EHR frame (Phase 8).
5. Still open from earlier phases: KB vendor, terminology service, criteria workflow,
   care-relationship source, retention, registry/region, LLM model, KB overlays, Kafka hosting, ASR.

## Next: Phase 8

Kubernetes / Helm / Terraform (Indian region), observability (OTel → Prometheus/Grafana/Loki),
k6 load tests against the latency targets, chaos tests for the degradation matrix,
Playwright end-to-end against a SMART sandbox, and the remaining compliance documents
(SRS, architecture/C4, STRIDE, ASVS L2, DPDP, CDSCO class note, retention policy).
