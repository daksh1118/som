"""Patient-level polypharmacy risk model, trained by the hospital's own team, run in **shadow mode**.

The model never decides whether a problem exists and is never shown to clinicians (principle 1):
it scores each check in the background so its predictions can be compared with outcomes and with
the rule engine before anyone decides whether it should ever be shown. See ADR-0016.
"""
