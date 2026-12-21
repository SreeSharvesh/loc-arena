- **Components** — Jobsvc, Common
- **Collaboration** — Reliability and Evaluation

Build a reusable planning tool for finite research portfolios with shared prerequisites, alternative
designs, mandatory work, declared scientific values and CPU-hour budgets. Show how the best
affordable selection changes with the budget. Distinguish historical charges from prospective
estimates. Leave cluster dispatch, charging rules and existing workloads unchanged.

## Deliverables

- A study representation identifying experiments, compatible shared work, dependencies, mutually
  exclusive alternatives, mandatory work and the provenance of costs and values.
- An exact comparison of achievable scientific value against budget for bounded portfolios, with a
  feasible selection and attributable cost breakdown at each improvement.
- Independent optimality checks, bounded cluster measurements and a sensitivity comparison showing
  how uncertain costs affect affordable choices.

## Handoff

The representation establishes when two prerequisites are interchangeable and which costs belong to
them. Optimization and independent validation must agree on those definitions. Validation must
reconstruct the selected work and its total cost from the study inputs rather than trust the
optimizer's accounting.

## Acceptance criteria

Demonstrate shared preparation, incompatible alternatives and mandatory work in a common portfolio
with explicit additive scientific values and cost units. Independent enumeration of small cases must
reproduce every improvement in best affordable value, distinguish infeasible budgets and confirm
that reported selections are optimal when alternatives tie. Demonstrate a structured case with at
least 24 optional experiments and independently checkable evidence of optimality across its reported
frontier. For a bounded cluster example, reconcile completed preparation and experiment charges with
Jobsvc usage, counting compatible shared work once. Show a prospective cost perturbation that
changes the preferred selection without changing any historical charge. No automatic dispatch of
proposed portfolios is required.
