# Phase 5 report: LLM gateway — extraction, ranking, explanations, verifier, evaluation

Date: 2026-11-30 · Rule engine 0.3.0 · Prompts p5.1

## Built

| Area | Contents |
|---|---|
| Client (`llm_gateway/client.py`) | OpenAI-compatible vLLM client: temperature 0, seed 0, JSON-schema guided decoding (`response_format` or vLLM `guided_json`), hard timeouts, logs sizes and latency only; `ScriptedLLM` test double |
| Hardening (`sanitize.py`, `prompts.py`) | NFKC, control/zero-width removal, PHI scrub, length cap, random data fence, data rule in every system prompt, injection-pattern flag |
| Extraction (S2) | LLM → schema → verifier → normaliser. Deterministic rule-based parser for Indian shorthand (OD/BD/TDS, 1-0-1, q8h, SOS, Hinglish "din me do baar", "ek goli", "chammach") as fallback. Always `requires_confirmation`. `POST /v1/extract/medication-orders` (with ranking of ambiguous brands) |
| Ranking (S4.4) | LLM picks a KB candidate id or "none". Verified; it only reorders and never resolves. `POST /v1/normalize?rank=true` |
| Explanations (S8) | Finding + KB text only (no identifiers) → verified LLM output, or a template in en / hi / hinglish. `GET /v1/checks/{id}/explanations` (SSE, interruptive first, `done` event) |
| Verifiers | Extraction (drug words, numbers, units, route, PRN against the text). Explanation (KB lexicon + INN-stem drugs, numbers, sources, URL/DOI, language) |
| Evaluation | 270 cases: 240 generated + 30 handwritten (EN + Hinglish); field-level precision/recall; markdown report in `reports/llm_eval_baseline.md`; real-model run via `SOM_LLM_EVAL_URL` |

## Test results (local, Windows, Python 3.12.13; PostgreSQL 16.2 embedded)

```
ruff / mypy --strict (138 files) / bandit     clean, 0 findings
pytest (with DB)                              608 passed, 3 skipped (pg_trgm parity; perf under coverage; real-LLM eval)
hallucination suite                           explanation 258/258 blocked; extraction 1383/1383 caught;
                                              0 false rejections on clean template and gold outputs
coverage                                      97.6 % total; llm_gateway 97.5–100 % per module;
                                              rule_engine 99.47/95.83, normalizer 98.82/98.84
rule evaluation, 30 meds                      p95 11–13 ms (budget 20 ms)
```

**Extraction baseline (rule-based parser):**

* generated set (240): 100 % exact. This **measures vocabulary coverage, not accuracy**,
  because the generator and the parser share the shorthand vocabulary.
* handwritten set (30): **76.7 % exact**. Misses: number words ("three days"), "3/7", "½ tab",
  comma-separated orders, "teen baar roz", "alternate days", and noise between the drug name
  and the frequency. These are the gaps the LLM is meant to close.

**The LLM itself was not evaluated:** no vLLM server or model was available. The suite is
ready (`SOM_LLM_EVAL_URL=http://… SOM_LLM_EVAL_MODEL=… uv run pytest tests/llm_eval`).

### Problems found and fixed

* The duration pattern read "400 din me teen baar" as a 400-day duration, which truncated
  the drug name. Fixed.
* The extraction verifier rejected correct output for one-letter prefixes ("T."). The
  parser and the verifier now share the prefix rule.
* False rejection of a correct explanation: an allergen named in a cross-reactivity
  finding's summary was treated as "not in input". The rule is now "any drug present in the
  input". A test-construction error (an injected drug that was actually in the input) was also corrected.
* Invisible Unicode characters had been written literally into source code twice by the
  tooling. Both were replaced with escapes; Ruff now guards against this (PLE2502/PLE2515).

## Open TODO(clinical-review) / review items

1. Hindi and Hinglish template frames need review by a native-speaking clinician.
2. The shorthand vocabulary (e.g. "subah" alone = once daily, "HS" = once daily at night,
   "Tab X OD" implying one tablet) needs clinician confirmation, plus department-specific shorthand.
3. Verifier policy: should explanations be allowed to name a drug **class** ("NSAIDs")?
   Currently allowed, because classes aren't in the lexicon. Should a stricter list be added?
4. Real-world evaluation data: a de-identified sample of genuine OPD orders is needed
   (consent / ethics), with dual annotation.

## Decisions needed from you

1. **Model choice and GPU sizing** for vLLM. It must handle Hinglish and support guided
   JSON decoding. This decides `SOM_LLM__MODEL` and the latency budget (explanation p95 ≤ 3 s).
2. **ASR:** in scope now (Whisper-class, self-hosted), or later? The transcript is already
   accepted by `/v1/extract/medication-orders`.
3. **Where explanation streaming is shown:** card detail only, or also the passive panel?
4. Still open: KB vendor, CDCI access, care-relationship source, retention, registry/region,
   KB overlays, CDS client onboarding, Kafka hosting.

## Next: Phase 6

Checks C04 (drug–disease), C06 (Child-Pugh hepatic), C08 (Beers 2023 / STOPP-START v3
encoding as data rules), C09 (ACB), C10 (QT burden), C11 (lab–drug), C12 (pregnancy and
lactation), C13 (AWaRe stewardship) and C14 (polypharmacy summary), each with ≥ 20 golden
cases. Criteria content itself must be pharmacist-authored: only synthetic fixtures are
committed.
