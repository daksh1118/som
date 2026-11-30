# ADR-0014: SMART on FHIR web app (Phase 7)

* Status: accepted
* Date: 2026-11-30

## Context

Clinicians need the passive alert panel, alert detail with explanations, the override
workflow, a medication timeline, and governance screens (KB releases, override analytics).
The app must be launchable from the EHR (SMART App Launch v2), meet WCAG 2.2 AA, and must
never weaken the backend's safety guarantees: no "no problems" claim when a check was
incomplete or unavailable, no blocking of prescribing, and no changes to orders.

## Decisions

1. **Stack.** React 19 + TypeScript (strict) + Vite 7, TanStack Query 5, React Router 7,
   React Aria Components for interactive widgets (dialog, radio group, buttons: focus
   management, keyboard support and ARIA by default). Native form controls everywhere else.
   Exact versions are pinned (`save-exact`, `package-lock.json`). Majors were chosen for
   known stability: Vite 8, TypeScript 7, Vitest 5 and ESLint 10 are follow-up upgrades.
2. **SMART launch on WebCrypto, without a SMART client library.** `src/auth/smart.ts`
   implements discovery (`.well-known/smart-configuration`), authorization code + **PKCE
   S256 only** (refused if the EHR doesn't support it), a random single-use `state` with a
   10-minute lifetime, token exchange and refresh. The common SMART JS client brought ~400
   transitive packages (including React Native shims) into the runtime bundle. The
   hand-written flow is ~250 lines with 13 unit tests, including the RFC 7636 test vector.
3. **Tokens stay in the tab.** The session (access/refresh token, launch context) is kept in
   `sessionStorage`. It closes with the tab and is never shared across tabs. `localStorage`
   is banned by lint. XSS is the remaining risk: React escaping, a lint ban on
   `dangerouslySetInnerHTML`, no third-party scripts, and a strict CSP at the ingress
   (Phase 8: `default-src 'self'; script-src 'self'; connect-src 'self' <FHIR/auth origins>;
   frame-ancestors <EHR origins>`).
4. **Same origin, no CORS.** The app and `/v1` are served from one origin (ingress in
   deployment, the Vite proxy in development). The agent API has no CORS configuration.
5. **Typed API contract with drift checks.** `web/openapi.json` is exported from the
   FastAPI app, and `src/api/schema.d.ts` is generated from it with `openapi-typescript`.
   CI fails if either is stale. Test fixtures (`src/test/fixtures/*.json`) are **generated
   by running the real backend workflow** (`scripts/export_ui_fixtures.py`) and are
   drift-checked too, so UI tests run against responses with the production shape.
6. **Safety-critical presentation logic is isolated and unit-tested** (`src/lib/coverage.ts`):
   "No potential medication problems found" requires three independent conditions (server
   `may_state_no_problems`, all 14 catalogue checks PERFORMED, zero findings). Any
   PARTIAL / NOT_PERFORMED / missing check makes the headline say the check is incomplete
   and that the absence of an alert is not evidence of safety. A service error shows
   "Medication safety check unavailable … Prescribing is not blocked".
7. **Live check semantics.** Draft edits re-run `POST /v1/checks` after a 600 ms debounce.
   The idempotency key is derived from the request body plus a per-page nonce, so identical
   requests replay. Rows with invalid fields are not sent (the field error is shown).
   While re-checking, the previous result stays visible, labelled out of date.
   Clinical queries are never served from a stale cache.
8. **Explanations over fetch-based SSE** (EventSource can't send `Authorization`), streamed
   per finding. They are attributed ("AI-written, checked against the alert data" vs
   "Standard explanation"), rendered as plain text, and shown below the rule-engine facts,
   which stay authoritative.
9. **Actions.** Accept / Override (coded reason; "other" requires a comment) / Modify order.
   "Modify order" records the intent and moves focus to the draft. The app never edits an
   order on its own. Each user intent has one idempotency key. Actions are disabled, with an
   explanation, when the result was not recorded.
10. **Demo mode** (`npm run dev:demo`): an in-browser MSW mock over the backend-generated
    fixtures, bannered "DEMO MODE — synthetic data … NOT FOR CLINICAL USE". It is
    eliminated from clinical builds at compile time (CI checks the bundle for mock code).

## Backend additions

* `GET /v1/me`, `GET /v1/config/ui` (override reasons, check catalogue, languages).
* `GET /v1/patients/{id}/medication-timeline`: S5 grouping and labels with the dated
  records behind them (same code path as checks: `reconciliation.timeline`). It requires a
  verified care relationship (unverifiable → 503, fail closed), and every read is audited
  in the hash chain (`timeline.read`).
* `POST /v1/kb/releases/{id}/retire`. Typed response models for KB and analytics routes.
  Release views include timestamps and the last gate evaluation.
* **Fix:** failed activation gates were rolled back together with the refused activation,
  so the release lifecycle lost the evidence. They are now stored in a separate transaction
  (`activate_recording_failures`, API and CLI).
* **Fix:** a problem-details extension named like a standard member (`status`) crashed the
  error handler (500 instead of 409 when retiring an already-retired release). Colliding
  extensions are now emitted as `ext_<name>`.

## Consequences

* UI strings are English only for now. Explanations are available in English, Hindi and
  Hinglish (server side). Localising the UI chrome is an open decision.
* A browser-level end-to-end suite (Playwright) and screen-reader testing on target
  hardware are Phase 8 / usability-validation work.
