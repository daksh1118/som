# ADR-0012: LLM gateway — scope, verification and fallbacks

* Status: accepted (model choice pending)
* Date: 2026-11-30

## Decision

The LLM (self-hosted, OpenAI-compatible vLLM, temperature 0, JSON-schema guided decoding)
has exactly three jobs, all in `services/llm_gateway`. It is never on the synchronous
check path, and it never decides whether a problem exists.

| job | input to the model | verifier | on failure / rejection |
|---|---|---|---|
| **Extract** orders (S2) | sanitised order text in a random-delimiter fence | every drug word, number, unit, route and PRN flag must be stated or implied by shorthand in the text; unsupported fields are cleared and an unsupported drug drops the order | rule-based parser (same verifier); result always `requires_confirmation` |
| **Rank** brand candidates (S4.4) | written text + KB candidate ids/labels | choice must be a supplied id or "none" | candidates unchanged. A valid choice only moves to the top; status stays `needs_clinician_selection` |
| **Explain** findings (S8) | the finding (no entry ids or patient identifiers) + its KB text | no KB drug or INN-stem drug absent from the input; no number absent from the input; no source other than `source_ref`; no URL/DOI; requested language; length | deterministic template (en / hi / hinglish); rejection reasons attached |

**Prompt injection (principle 8).** Inputs are NFKC-normalised, stripped of control and
zero-width characters, PHI-scrubbed and length-capped, then wrapped in a per-request random
fence the data cannot close. The system prompt says fenced content is data. Instruction-like
input is flagged to the clinician. Safety does not rely on the model obeying: the verifiers
check outputs against the input regardless.

**Ranking cannot auto-resolve.** A ranking model that is wrong is the main cause of hazard
H-NORM-01 (wrong brand mapping), so its choice is only a suggestion the clinician confirms.

**Evaluation.** 270 cases (240 generated + 30 handwritten, English and Hinglish), scored
field by field for precision and recall. The generated set shares vocabulary with the
rule-based parser, so the baseline's 100 % there measures coverage. The handwritten set
(76.7 % exact for the baseline) is the meaningful one. The real model is scored when
`SOM_LLM_EVAL_URL` is set.

## Consequences

* Explanations stream over SSE (`/v1/checks/{id}/explanations`), interruptive first. Each
  is independent, so one slow or rejected output does not delay the others beyond the 3 s timeout.
* Changing a prompt is a code change (`PROMPT_VERSION`) and must re-run the evaluation
  and hallucination suites.
