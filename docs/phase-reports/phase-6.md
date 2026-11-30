# Phase 6 report: C04, C06, C08–C14

Date: 2026-11-30 · Rule engine 0.4.0 · Check policy 0.4.0 · Synthetic KB 0.1.0-synthetic (20 ingredients, 25 criteria)

## Built

| Check | Implementation | Inputs it reports as missing |
|---|---|---|
| C04 drug–disease | KB rules × active conditions; ICD-10 category-prefix match | conditions unavailable → NOT_PERFORMED; none on file → note |
| C06 hepatic | Child-Pugh (bilirubin incl. µmol/L, albumin incl. g/L, INR, coded ascites/encephalopathy) when liver disease is recorded | missing components → score range, PARTIAL; labs/conditions unavailable → NOT_PERFORMED |
| C08 older adult | Beers / STOPP / START logic types; START = potential omission | age unknown → NOT_PERFORMED; eGFR/conditions unavailable → PARTIAL |
| C09 ACB | Distinct-ingredient score, flag ≥ 3, total always as a note | unmapped medicines → PARTIAL |
| C10 QT | ≥ 2 known-risk, or 1 + QTc > 500 ms (ms/s units) | no QTc with one known-risk drug → PARTIAL |
| C11 lab–drug | `lab_threshold`, `lab_missing`, `drug_with_egfr_below` rules from the KB | labs unavailable → NOT_PERFORMED; missing result → PARTIAL |
| C12 pregnancy/lactation | KB flags when status is known; FHIR pregnancy-status Observation mapped | unknown status in a possibly pregnant/lactating patient → PARTIAL |
| C13 AWaRe | Watch/Reserve flags; draft antibiotics without indication; KB-gap reporting | antibiotic without a KB category → PARTIAL |
| C14 polypharmacy | ≥ 5 / ≥ 10 current entries; always INFO | history unavailable → PARTIAL (lower bound) |

Also: typed criteria logic with import-time validation and a generated schema;
migration 0004 (new criteria sets); policy 0.4.0; context wiring (conditions availability,
pregnancy status, LOINC list derived from policy + KB lab rules); CDS prefetch extended;
C14 forced to INFO in S7; the golden harness extended (conditions, pregnancy, indications).

## Test results (local, Windows, Python 3.12.13; PostgreSQL 16.2 embedded)

```
ruff / mypy --strict (147 files) / bandit     clean, 0 findings
pytest (with DB)                              826 passed, 3 skipped (pg_trgm parity; perf under coverage; real-LLM eval)
golden cases                                  304 (all 14 checks; ≥ 20 each)
coverage                                      97.8 % total; rule_engine 99.64/96.43, normalizer 98.82/98.84
rule evaluation, 30 meds, all 14 checks       p95 11–13 ms (budget 20 ms)
hallucination suite                           still 100 % blocked, 0 false rejections
```

**Acceptance criterion 2 now holds in both directions:** "no problems found" is impossible
while any check is not fully performed (property test), and is reached with complete data
and no problems (new test).

### Problems found and fixed

* **KB import to PostgreSQL failed** for criteria logic holding decimals (`threshold: 5.5`):
  JSONB can't take `Decimal`. Logic is now stored in its canonical JSON form, and the
  import → load round-trip keeps the release checksum (integration test).
* **Explanation verifier false rejection:** C09 findings cite several sources joined by
  `;`. The verifier now accepts any source contained in the finding's `source_ref`.
* The validator immediately rejected the Phase-1 placeholder START rule, which is the
  intended effect of typed criteria.
* Golden YAML in flow style split titles containing commas. Titles are now quoted.

## Open TODO(clinical-review) items

1. **All criteria content is synthetic.** Pharmacists must author the real Beers 2023,
   STOPP/START v3, ACB, CredibleMeds (licence), WHO AWaRe, pregnancy/lactation and lab–drug
   rules. The typed logic shapes may need extending, e.g. Beers "avoid unless…" conditions,
   STOPP duration-based criteria ("PPI > 8 weeks"), and dose-dependent ACB.
2. **C06:** compute Child-Pugh only when liver disease is recorded (the current rule)? The
   K72 proxy for encephalopathy, scoring code presence as 2 points, and applying only the
   lowest-class rules when incomplete all need review.
3. **C10:** QTc threshold 500 ms; sex-specific thresholds? The 30-day look-back?
4. **C12:** the childbearing band 12–55; whether unknown lactation status should make the
   check PARTIAL (it does now, for drugs with lactation flags).
5. **C13:** should indications be required for active (not just draft) antibiotics?
6. **C04:** SNOMED subsumption (needs the terminology service).
7. 304 golden cases await pharmacist sign-off.

## Decisions needed from you

1. **Criteria authoring workflow:** who authors and who reviews the real criteria content
   (YAML in a governed repository vs an authoring UI), and the licences (CredibleMeds;
   commercial KB vendor).
2. **Terminology service:** Snowstorm with SNOMED CT + India Drug Extension, for subsumption
   (C04/C08) and code mapping. This depends on NRCeS access.
3. Still open: KB vendor, care-relationship source, retention, registry/region, LLM model,
   KB overlays, EHR onboarding, Kafka hosting, ASR.

## Next: Phase 7

React + TypeScript SMART-on-FHIR app (Vite, TanStack Query, accessible components):
prescription panel with live alerts, alert detail (source, rationale, evidence labels,
streamed explanations), override dialog (coded reasons), patient medication timeline,
KB release manager, and override analytics dashboard.
