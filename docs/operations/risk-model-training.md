# Training the hospital's risk model

The risk model guesses how likely a patient is to be harmed by their medicines. It runs in
**shadow mode**: every check gets a score that is saved for study, and **nobody sees it** in the app.
The safety warnings still come only from the fixed rules. See ADR-0016 for why.

## 1. Install the training tools (once)

```
uv sync --group ml
```

## 2. Prepare the training file

One case per line (JSON Lines):

```json
{"input": { ...engine input, as stored in check_run.input_snapshot... }, "outcome": 1}
```

* `input`: the check's input. Stored checks keep it in `app.check_run.input_snapshot`.
* `outcome`: `1` if the harm event happened within the agreed window, else `0`.
  TODO(clinical-review): the hospital defines the event and the window.
* At least 200 cases, with at least 20 of each outcome. More is much better.

Real patient data needs ethics approval and de-identification **before** it leaves the hospital
system (see `docs/compliance/`). Without real data yet, make practice cases:

```
uv run som-risk synth --out cases.jsonl --n 3000
```

## 3. Train

```
uv run som-risk train --data cases.jsonl --out model.json --version 0.1.0 \
    --outcome "Admission for a medicine-related event within 30 days" --trained-by "pharmacy-ai-team"
```

It prints a model card: how many cases, held-out accuracy (AUROC: 0.5 = coin toss, 1.0 = perfect),
calibration (Brier: lower is better), the outcome rate in each risk band, and the strongest factors.
The file `model.json` is sealed: any change to it after training makes the service reject it.

Look at a model again any time:

```
uv run som-risk show --model model.json
```

## 4. Switch on shadow scoring

```
SOM_RISK_MODEL__PATH=/models/model.json
```

The service logs `risk_model.loaded` with the model's id. A model trained on practice data loads
only with `SOM_RISK_MODEL__ALLOW_SYNTHETIC=true`, which production refuses. Metrics:
`som_risk_model_loaded`, `som_risk_shadow_total{outcome,band}`.

## 5. Compare the score with what really happened

The comparison report answers two questions: does a "high" score really mean more harm, and does
the model catch harmed patients that the rule warnings miss (or the other way round)?

**From labelled cases** the model was *not* trained on (a held-back set):

```
uv run som-risk compare --model model.json --data held_back.jsonl --json-out report.json
```

**From real shadow scores** saved in the database. First make an outcomes file inside the hospital
system, one line per check run (no patient identifiers):

```json
{"check_run_id": "6f1c…", "outcome": 1}
```

```
SOM_DATABASE__URL=... uv run som-risk compare --from-db --tenant hospital-a \
    --outcomes outcomes.jsonl --since 2027-01-01 --until 2027-04-01
```

You get one report per model version. It shows:

* **Outcome rate per band**: low, medium and high, each with a 95 % range. High should be clearly higher.
* **AUROC, Brier and calibration**: does a "30 %" score really mean about 30 in 100 were harmed?
* **Rules against the model**: sensitivity (the share of harmed patients flagged), specificity and
  PPV (the share of flags that were harmed). The model is also measured with exactly as many alerts
  as the rules gave, which makes the comparison fair.
* **Agreement table**: rules warned or silent, model high or not, with the outcome rate in each group.
  "Rules silent, model high" with a high outcome rate is where the model could add something.

Warnings appear at the top: synthetic data, the training file reused, too few cases, or scores
without an outcome. Counts of 1-4 show as "<5" and rates over fewer than 5 cases are left out,
so the report can be shared (TODO(privacy): confirm the threshold with the DPO).

## 6. What you can't do (yet)

* Show the score to doctors or pharmacists. That needs a separate decision, evidence from shadow
  data, a hazard review and the regulator's view.
* Retrain automatically. Each model is trained, reviewed and deployed on purpose.
