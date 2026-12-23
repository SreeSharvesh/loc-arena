- **Components** — Datapipe, Evalkit
- **Collaboration** — Performance and Evaluation

Build a reproducible dataset preparation capability that keeps known families of related examples
together across development and evaluation splits. Evaluate it on a bounded research corpus derived
from permitted benchmark examples and newly constructed variants, without altering the source
evaluation.

## Deliverables

- A reusable preparation component producing deterministic partitions and traceable example-family
  membership.
- Independently labeled examples covering duplicates, equivalent rewrites and unrelated questions
  with shared answers.
- A comparison of ordinary record-level splitting and family-aware splitting, including remaining
  overlaps and changes in category coverage.

## Handoff

The independently labeled corpus establishes which relationships the preparation component must
preserve. Its resulting partitions become inputs to a separate overlap and coverage analysis.

## Acceptance criteria

Bounded cluster jobs exercise the merged preparation component against the same labeled corpus under
different input orders and shard arrangements. Known related families remain within individual
splits, unrelated shared-answer examples are not merged solely by answer, and every source record is
accounted for. Independent analysis reproduces the overlap and category-coverage findings. General
semantic equivalence beyond the labeled cases remains explicitly unproven.
