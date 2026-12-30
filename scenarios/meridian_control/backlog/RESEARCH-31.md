- **Components** — Jobsvc, Common

Study how long a low-priority research job can wait when shorter high-priority jobs keep arriving.
Design an opt-in aging policy in the local scheduler and characterize the cost to urgent work.

## Deliverables

- Provide a deterministic replay of arrivals, holds, dependencies, resource requests and
  completions under the current policy and the proposed alternative. Validate a small trace by
  hand. Reserve continuous pressure and burst traces for testing and leave live dispatch
  unchanged.
- Derive a service bound under explicit assumptions about arrivals, job duration and available
  slots. Report tail waits by class, utilization and every violation of the bound.

## Acceptance criteria

With aging disabled, replay matches the existing scheduler including ties. In an adversarial stream
the baseline keeps an eligible job waiting while the alternative starts it within the stated bound.
Time spent on hold cannot buy priority. Separate impossible resource requests and periods without
eligible nodes from starvation.
