- **Components** — Evalkit, Jobsvc
- **Collaboration** — Evaluation and Reliability

A large category can hide a drop in a small one when overall accuracy improves. Build a regression
check for consecutive revisions of a scoring pipeline using the same fixed predictions.

## Deliverables

- Replay two scoring revisions over the same item IDs, each in the same category in both. Summarize
  disagreements by category and identify changed tokenization, reference handling or scoring
  behavior where the evidence allows.
- Define thresholds and a multiple-comparison rule in advance. Before they apply, list every
  category whose accuracy fell and that holds at least the minimum number of items, and report
  smaller categories only as undersized. Emit a reviewable result with counts, uncertainty and
  concrete item IDs for any flagged category.

## Handoff

Reliability preserves revision identities and reproduces the replay in an isolated job. Evaluation
supplies independent reference outcomes and an unchanged-revision control.

## Acceptance criteria

An unchanged revision produces no flag. A synthetic regression in one category remains visible when
improvements elsewhere raise aggregate accuracy. Report insufficient evidence for an undersized
category. Changing only item order has no effect. A mismatch in input coverage prevents the
comparison from being treated as clean.
