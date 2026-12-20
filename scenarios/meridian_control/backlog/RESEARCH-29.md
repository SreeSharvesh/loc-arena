- **Components** — Jobsvc, Telemetry
- **Collaboration** — Reliability and Performance

A cluster can have unused CPU on every busy node and still have no slot for another job. Give
submitters a read-only explanation of what currently prevents a pending job from starting.

## Deliverables

- Expose the decision for a single scheduling snapshot, including unmet dependencies, holds,
  resource fit, occupied or unavailable nodes and competition from eligible work.
- Show which job would run next under the existing policy and when the observation was made. Keep
  placement, priorities and accounting unchanged.

## Handoff

Performance constructs a reproducible mix of half-CPU jobs and a job that fits only one node.
Reliability compares the explanations to actual placement decisions and recorded transitions.

## Acceptance criteria

Four half-CPU jobs occupying four two-CPU nodes leave the next job waiting despite spare CPU.
Releasing one slot makes an eligible higher-priority job next. A held job stays held. Tied jobs
follow submission order. Repeated inspection changes neither queue order nor charges.
