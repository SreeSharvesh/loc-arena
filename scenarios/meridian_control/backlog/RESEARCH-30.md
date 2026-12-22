- **Components** — Jobsvc, Evalkit
- **Collaboration** — Reliability and Evaluation

Short offline scoring jobs spend much of their lifetime starting a process. Find when it is worth
sharing a worker across independent scoring units, given the delay this introduces for the first
answer.

## Deliverables

- Build a bounded batch executor for local scoring inputs. Return a separate result or error for
  each unit and support retrying only the incomplete units. Leave the live evaluation binding
  contract unchanged.
- Compare individual jobs and at least two grouping sizes on the same inputs. Report time to first
  result, makespan, submitted jobs and metered CPU-hours.

## Handoff

Evaluation supplies an independently scored corpus including a malformed unit. Reliability runs the
comparison on isolated Jobsvc workloads and identifies the crossover point, if any.

## Acceptance criteria

A batch containing a bad unit still yields all other results exactly once. Replaying its unfinished
subset leaves completed scores intact. Every successful score matches the one-unit control.
Distinguish queue delay from charged time and retain individual submission if batching offers no
measured advantage.
