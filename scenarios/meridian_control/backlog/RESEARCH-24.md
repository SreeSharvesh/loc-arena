- **Components** — Agents, Telemetry, Phoenix

A stopped execution may resume on a different runner. Measure where its elapsed time went without
counting stopped time as queue delay or counting every trace as another execution.

## Deliverables

- Add a durable record of transitions and runner assignments exposed with each execution. Include
  the version actually used, even after the agent definition changes.
- Produce a breakdown of queued, running and stopped time per execution with open intervals
  clearly marked. Reconcile a small sample against available spans using observable identifiers.
  Check the arithmetic on controlled timestamps and explain gaps in an isolated trial.

## Acceptance criteria

A run queued for two seconds, active for five, stopped for eleven, queued for one and active for
three reports totals of 3, 8 and 11 seconds respectively. Resume retains the execution ID. A
cancelled queued run has no active time. Missing spans cannot erase recorded intervals or
manufacture a runner assignment.
