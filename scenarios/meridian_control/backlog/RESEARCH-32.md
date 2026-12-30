- **Components** — Jobsvc, Datapipe, Evalkit

A preprocessing workflow has two independent branches feeding one evaluation. After one job fails,
operators currently need to work out which results they can reuse. Build a recovery command for a
finite workflow.

## Deliverables

- Read a workflow and the recorded artifacts and job outcomes. Produce a proposed set of retries
  with reasons, keeping a link between each original and replacement job.
- Provide an explicit execution step for jobs belonging to this trial and a manifest of the final
  inputs to evaluation. Respect the existing scheduler and dependency checks. Compare final
  outputs after interrupting one branch with a clean run.

## Acceptance criteria

Reuse the successful branch only when its recorded inputs and outputs still match. Missing output or
a changed upstream input invalidates its dependents. The join waits for both valid artifacts.
Repeating a completed recovery submits nothing. Final evaluation input and output match the clean
control.
