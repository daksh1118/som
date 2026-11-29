# ADR-0010: S7 prioritisation, CDS Hooks cards and override suppression

* Status: accepted (reviewers: TODO(clinical-review))
* Date: 2026-11-30

## Decision

**Final severity.** Base severity is escalated one step per active policy modifier
(age ≥ 80 for C02/C05/C07; eGFR < 30 for C02/C07, using C05's creatinine selection).
Escalation is capped at *major*: the system never turns anything into a contraindication on its own.

**Tiers.**

| tier | rule |
|---|---|
| interruptive | final contraindicated; or final major with every medicine draft / confirmed-active — **and** at least one draft (contraindicated findings among existing medicines still interrupt) |
| passive | other major / moderate |
| info | minor |
| suppressed | same clinician overrode the same problem for the same patient within 30 days |

"Same problem" (`suppression_key`) = check + kind + rule + ingredients. It does not depend
on order ids, so re-drafting the same order stays suppressed. Suppressed findings are
persisted and audited, never shown as cards. If the override lookup fails, nothing is
suppressed: the safe failure is showing the alert.

**De-duplication.** Findings about the same medicines and ingredients form one group. The
most severe is the card, and the rest are listed in it as related findings.

**CDS Hooks cards.**

* Only interruptive primaries become `warning` / `critical` cards. Everything else is
  counted in one `info` card linking to the passive panel.
* Each card carries: a summary under 140 characters, severity (and modifiers), tier,
  medicines with evidence labels, rule id, KB version, source citation, the KB management
  note, coded override reasons, and a SMART link. A structured `extension.som` mirrors
  this for machines.
* **No `suggestions`**: the specification forbids autonomous prescription changes and
  treatment recommendations. "Suggested actions" are rendered as the KB management note
  plus links, never as order-modifying actions.
* Operational failure never produces an HTTP error or an empty card list. It produces
  one "Medication safety check unavailable" card.
* Card uuid = persisted finding id, so CDS `feedback` maps straight to clinician actions.

**Override reasons** are a coded list in the policy. `other` requires a comment. Comments
are stored but never written to logs or the audit chain.

## Consequences

Analytics counts *shown* alerts (interruptive + passive) by the requester's department,
and actions by the actor's department.
