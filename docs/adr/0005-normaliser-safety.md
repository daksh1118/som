# ADR-0005: Normaliser resolution order and auto-accept safety rules

* Status: accepted (reviewers: TODO(clinical-review))
* Date: 2026-11-28

## Context

A wrong brand → ingredient mapping makes every downstream check run against the wrong
medicine (hazard H-NORM-01). The specification orders resolution as code → brand → trigram
→ LLM candidate choice → clinician selection below a confidence of 0.85.

## Decision

1. Exact matches (SNOMED code, KB id, normalised brand name, ingredient name or synonym)
   resolve with confidence 1. A brand name shared by several products **always** needs
   clinician selection.
2. Fuzzy matching uses an **in-memory, pg_trgm-compatible** trigram index: the same
   padding, word splitting and Jaccard score. This keeps a database round-trip off the
   300 ms synchronous path. `PgTrgmCandidateSearch` uses the database index, and an
   integration test asserts the scores are identical.
3. A fuzzy top match is auto-accepted only if **all** of the following hold:
   * score ≥ `normaliser_min_confidence` (0.85);
   * the runner-up is more than `normaliser_ambiguity_margin` (0.05) behind;
   * every number in the text (e.g. "650") appears in the candidate's name or strengths.
     "Synthamol 650" never auto-maps to "Synthamol 500".
4. An unresolved medicine, or one needing selection, is **excluded** from checks and
   reported in every affected check's reasons (status PARTIAL). It is never assumed safe.
5. Strengths are stored per unit of presentation in UCUM base units. Unit factors are
   exact fractions, so "every 8 h" is exactly 3 administrations a day and limits aren't
   crossed by rounding.
6. LLM candidate ranking (step 4) arrives in Phase 5. It may only choose an id from the
   candidate list, and its choice is subject to rules 3 and 4.

## Consequences

More medicines go to clinician selection than with a pure threshold. That is intentional
and measurable: the selection rate becomes a Phase 4 analytics metric.
