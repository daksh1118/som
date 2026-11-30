# Usability notes for the alert UI (IEC 62366-1)

Status: design input and formative-evaluation plan. Summative evaluation with
representative users is **not yet done**. TODO(clinical-review): a usability engineer and
clinical safety officer must review the use specification and hazard-related use scenarios.

## Use specification (draft)

| Item | Content |
|---|---|
| Intended users | Doctors (primary) prescribing in Indian hospitals and OPDs; clinical pharmacists (review, KB governance); admins and auditors (configuration, analytics) |
| Use environment | Busy OPD / ward workstations launched from the EHR; interruptions frequent; shared workstations; variable screen sizes (≥ 1280 px typical; must reflow to 320 px) |
| User profile | English-literate clinicians; explanations also in Hindi / Hinglish; varying familiarity with CDS; may use keyboard only or screen magnification |
| Operating principle | The app shows potential problems for review; it never blocks prescribing or changes orders. The EHR remains the system of record |

## User interface characteristics related to safety

| UI characteristic | Hazard-related use scenario | Design measure | Verification |
|---|---|---|---|
| Result headline | User reads "no alerts" as "safe" when checks were incomplete | Headline says "Check incomplete … The absence of an alert is not evidence of safety"; "No potential medication problems found" only with all 14 checks performed and no findings | `coverage.test.ts` (8 cases), `PrescriptionPanel.test` "shows tiered alerts…" |
| Service unavailable | User assumes the check ran | "Medication safety check unavailable. No check was performed … Prescribing is not blocked — review the medication list manually" (role=alert); no headline is shown | `PrescriptionPanel.test` "shows 'check unavailable'…" |
| Degraded context | User assumes history was considered | Server banners shown verbatim ("Patient history unavailable — only the draft orders were checked.") | `PrescriptionPanel.test` "drafts-only banner" |
| Stale result while re-checking | User acts on results for previous orders | "Re-checking — the results below are for the previous version of the orders"; results dimmed; `aria-busy` | visual; `PrescriptionPanel.tsx` |
| Ambiguous brand | Wrong product checked | Unresolved drafts aren't checked; the user must choose from KB candidates ("It is not checked until you choose"); unrecognised medicines are stated | `PrescriptionPanel.test` candidate + unrecognised tests |
| Free-text orders | Extracted order differs from intent | Nothing is added without ticking each order; unread fields listed; source shown (model vs rule-based); a dose is never paired with a guessed unit | `PrescriptionPanel.test` "adds orders … after explicit confirmation", `drafts.test` "never pairs a dose with a guessed unit" |
| Alert fatigue | Important alert missed among many | Tiers: High priority first, For review, Information (quiet), Hidden-after-override (collapsed); each card has a 140-character summary | `coverage.test` ordering; S7 server tests |
| Colour perception | Severity misread | Severity and status carry text and glyphs, not colour alone; contrast ≥ 4.5:1 (most tokens ≥ 7:1, both themes); forced-colours support | contrast computed in Phase 7 report; axe-core in tests |
| Override | Override without reason; accidental double submission | Coded reason required; "other" requires a comment; one idempotency key per dialog | `PrescriptionPanel.test` override flow |
| Explanation trust | Model text read as authoritative | Explanations shown under the rule facts, labelled AI-written (verified) vs template, with "if they differ, the alert data applies" | `screens.test` alert detail |
| KB governance | Self-approval; accidental retirement of the active KB | Activate disabled for the importer with the reason shown (server enforces); retire requires confirmation that states the consequence; Cancel is first | `screens.test` KB manager |

## Accessibility (WCAG 2.2 AA)

* Automated: axe-core runs in the tests for the prescription panel, override dialog, alert
  detail, timeline, KB manager and analytics (0 violations; colour contrast is checked
  separately because jsdom has no layout).
* Keyboard: all actions are buttons or native controls; dialogs trap focus and return it
  (React Aria); skip link; visible 3 px focus ring; targets ≥ 24 × 24 px.
* Screen readers: live region announces check status; tables have captions and scoped
  headers; the timeline chart is `aria-hidden` with an equivalent table.
* TODO: manual testing with NVDA / JAWS / VoiceOver and at 200–400 % zoom on target hardware.

## Formative evaluation plan (to schedule)

1. Think-aloud sessions with 5–8 doctors (OPD and ward) on the demo build (`npm run dev:demo`):
   tasks — prescribe with an interaction; resolve an ambiguous brand; override with a
   reason; recognise an incomplete check; recognise a service outage.
2. Measure: task success, time, errors, and specifically whether any participant interprets
   an incomplete check as "safe" (target: none).
3. Feed findings into the hazard log (H-UI-*) and this file.
