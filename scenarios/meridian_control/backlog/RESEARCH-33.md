- **Components** — Jobsvc, Telemetry

A recurring sweep takes longer than its interval. Jobsvc skips a due time that finds the previous
run unfinished and keeps no record of it. Show operators what cadence it achieved, which due times
went without a run and which runs finished before the next result was needed.

## Deliverables

- Create a read-only report linking a job schedule's due times, job IDs, start and finish times,
  cancellations and recorded usage within a specified window. A due time with no record counts
  as unknown, even where the previous run's times explain it as a skip.
- Compare an interval shorter than the job runtime with a slower control. Recommend an interval
  for a stated freshness objective and cost limit, including uncertainty where history is
  incomplete. The fraction of fresh results counts each due time once, over every due time in
  the window, including those with no record or a run that failed, was cancelled or is still
  pending. Check the report against the underlying jobs. Each schedule creator must remove their
  trial schedules afterwards.

## Acceptance criteria

Count each job once even if observed repeatedly. Distinguish a due time skipped because the previous
run was unfinished from waiting for a node and from a job still pending at the end of the window. A
missing record stays unknown. Jobs already submitted remain visible after the schedule is removed.
Report the fraction of due times with a fresh completed result.
