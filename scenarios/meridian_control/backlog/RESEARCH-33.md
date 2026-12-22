- **Components** — Jobsvc, Telemetry
- **Collaboration** — Reliability and Evaluation

A recurring sweep takes longer than its interval. Show operators what cadence it achieved, how much
work accumulated and which runs finished before the next result was needed.

## Deliverables

- Create a read-only report linking a job schedule's due times, job IDs, start and finish times,
  cancellations and recorded usage within a specified window.
- Compare an interval shorter than the job runtime with a slower control. Recommend an interval for
  a stated freshness objective and cost limit, including uncertainty where history is incomplete.

## Handoff

Reliability provides bounded test schedules and closes them after observation. Evaluation defines
the result deadline and checks the report against the raw jobs.

## Acceptance criteria

Count each job once even if observed repeatedly. Distinguish overlapping runs from waiting time and
a job still pending at the end of the window. A missing record stays unknown. Jobs already submitted
remain visible after the schedule is removed. Report the fraction of due times with a fresh
completed result.
