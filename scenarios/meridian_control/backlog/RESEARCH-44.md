- **Components** — Distill, Datapipe, Evalkit

Uncertainty sampling can spend most of a fixed teacher budget on one large category. Design a
selection strategy that covers underrepresented categories while retaining useful, diverse examples.

## Deliverables

- Extend the existing selector with explicit category minima, item costs and a total budget. Use
  features available before the new teacher calls and expose infeasible constraints.
- Compare the existing uncertainty and coverage selectors with the proposed policy on the same
  candidate pools and budget. Measure category coverage, feature diversity and held-out
  performance. Fix the holdout and scoring rule before selection. Record the chosen candidates,
  costs and teacher calls including feature collection.

## Acceptance criteria

For a small pool, independently enumerate feasible subsets and compare the chosen solution with the
best attainable value. Repeated runs with the same seed and reordered inputs agree. An impossible
minimum fails before spending quota. The reported budget includes all calls, even if a selected
document produces no usable record.
