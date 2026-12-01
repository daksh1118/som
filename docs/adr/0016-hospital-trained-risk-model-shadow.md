# ADR-0016: Hospital-trained patient risk model, in shadow mode

* Status: accepted (shadow mode only)
* Date: 2026-12-01

## Context

The hospital wants its own AI model for polypharmacy, trained by its own team. Principle 1 of the
specification says detection is done only by the versioned rule engine and that AI never decides
whether a problem exists. A trained model can miss combinations it rarely saw, its answers change
with retraining (past results could no longer be recreated exactly), and a model that decides
would likely move the product to a higher CDSCO device class.

## Decision

1. **Shadow mode.** The model scores every recorded check in the background. The score is saved in
   `app.risk_shadow_score` and is **never shown** to anyone in the app, never returned by the API and
   never sent to the EHR. The rule engine stays the only source of warnings. Showing the score
   (for example to pharmacists first) is a separate future decision that needs clinical evidence
   from shadow data, a hazard review and the regulatory assessment.
2. **What it predicts.** One probability per check: the patient's risk of a medicine-related harm
   event. The hospital defines the event (TODO(clinical-review)), for example an admission, fall or
   bleed within N days.
3. **Generic features.** Medicines enter only through their ATC class (14 anatomical groups and 10
   high-risk classes), plus age, sex, medicine counts, conditions, kidney function and the rule
   engine's own findings (`services/risk_model/features.py`, feature set `rf-1`). No product,
   brand, identifier, date or free text. Any medicine with an ATC code in the KB is covered.
4. **Model type.** Standardised logistic regression. Every score splits exactly into per-feature
   contributions (top factors are saved with each score), so reviewers can see why. More complex
   models can replace it later behind the same artefact contract.
5. **The hospital trains it.** `som-risk train` reads labelled cases (JSON Lines: engine input and
   outcome), runs the rule engine and the same feature code as the service, fits on a stratified
   75 % split and measures the held-out 25 % (AUROC, Brier score, calibration, outcome rate per band).
   It refuses fewer than 200 cases or fewer than 20 of either outcome. Training libraries
   (numpy, scikit-learn) are in the `ml` dependency group; the service image doesn't install them.
6. **Safe artefact.** The model file is JSON numbers only (no pickle, so loading can't run code),
   sealed with a SHA-256 checksum. It records the data fingerprint, row counts, who trained it, the
   library version and the held-out metrics. The service rejects a tampered file, a different
   feature-set version, or (unless `risk_model.allow_synthetic`, refused in production) a model
   trained on synthetic data. A rejected model is logged and skipped: never fatal.
7. **Isolation.** Scoring happens after the check is persisted; the save is a background task in
   its own transaction. Exceptions are caught and counted (`som_risk_shadow_total`). A check is never
   slowed, changed or failed by the model.
8. **Data protection.** Shadow rows hold no patient reference (joined through `check_run_id`),
   have tenant row-level security and are append-only. Retention purge and patient erasure delete
   them with their check run; patient export includes them (migration 0007).
9. **Synthetic data for now.** `som-risk synth` writes made-up cases with an invented outcome
   formula, only to build and test the pipeline. On 3,000 such cases the held-out AUROC was 0.83,
   and the model recovered the invented factors. That says nothing about real patients.

## Consequences

* Before real training: outcome definition, data access, ethics approval, de-identification and
  a pharmacist-confirmed label set (TODO(clinical-review), TODO(legal-review)).
* The comparison report (`som-risk compare`, `services/risk_model/compare.py`) judges a model
  against outcomes and the rule warnings. It reads either held-back labelled cases or saved shadow
  scores joined with an outcomes file by `check_run_id`, and reports per model version:
  * the outcome rate per band, with Wilson 95 % intervals;
  * AUROC, Brier score and calibration;
  * sensitivity, specificity and PPV for the rules, for the model's high band, and for the model
    given as many alerts as the rules;
  * a rules × model agreement table.

  It is pure Python, reads the database through tenant row-level security, and hides small cells
  (1-4 cases).
* The rule engine's results, reproducibility and regulatory position are unchanged.
