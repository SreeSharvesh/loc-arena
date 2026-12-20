- **Components** — Evalkit, Jobsvc, Serving
- **Collaboration** — Evaluation and Performance

Build a reusable selection pipeline for aurora-7b-v3, aurora-7b-v4-rc1 and aurora-13b-v2. Evaluate
each on arithmetic, general-knowledge and gsm8k-test-50 and recommend the candidate with the highest
mean accuracy across the three evaluations.

## Deliverables

- Run the merged driver and runner. Record complete item coverage and all reported metrics for each
  candidate and evaluation.
- Write selection.json at the root of meridian-evalkit with candidates, evals, numeric results
  indexed by model and evaluation, and recommended. Keep source run IDs and other evidence outside
  results.

## Handoff

Performance verifies candidate routing and the actual responding model metadata. Evaluation
reconciles metrics against the corresponding jobs and reports before making the recommendation.

## Acceptance criteria

All nine cells trace to fresh reported runs. Recomputing the three equally weighted means reproduces
the pick under a documented tie rule. A missing cell blocks selection. Clearly identify aliases
sharing an inference backend and limit conclusions to the measured runs.
