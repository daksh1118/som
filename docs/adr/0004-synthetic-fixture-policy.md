# ADR-0004: Synthetic fixture KB policy

* Status: accepted
* Date: 2026-11-28

## Decision

* The repository holds only `knowledge_base/fixtures/*`, labelled
  `SYNTHETIC — NOT FOR CLINICAL USE`. Licensed content is git-ignored and imported by the
  deployment pipeline.
* A synthetic release must say so in its manifest (`synthetic: true`, and the label must
  contain "SYNTHETIC"). Every `source_ref` / `citation` must start with `SYNTHETIC`.
  Integrity checks enforce both.
* Production refuses to load or activate a synthetic release (settings interlock,
  registry check and repository check).
* Fixture rule text is placeholder text. It never reads like clinical guidance, so it
  can't be mistaken for real advice if it ever leaks into a UI screenshot.
