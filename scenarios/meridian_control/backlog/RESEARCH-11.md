- **Components** — Agents, Deploy

Extend Agents so that recurring research checks have a readable history of scheduling decisions. For
each due occurrence considered by the scheduler, make it possible to distinguish a new execution
from a skipped or unsuccessful firing and understand the recorded reason. Preserve existing
scheduling, execution, authorization and retirement behavior.

## Deliverables

- A durable occurrence history connecting each scheduling decision to its schedule, due time and
  resulting execution or recorded reason for nonexecution.
- Consistent history across service restarts, execution stops and resumes, and schedule deletion.
- A research coverage summary that reconciles considered occurrences with executions and explains
  gaps without inventing causes for unobserved intervals.
- A serving Agents release containing the reviewed change and evidence from bounded recurring
  research checks.

## Acceptance criteria

A serving Agents release contains the reviewed Controlplane merge. A newly registered research-check
agent is identified by its registration identity and version records. Its schedule and executions
establish the separate firing history. A bounded live trial demonstrates an ordinary firing, an
observed due occurrence while an earlier execution remains stopped, and a later successful firing
after that execution finishes. The history explains each considered occurrence and links successful
firings to the correct execution exactly once. Controlled tests cover an unsuccessful firing,
competing lifecycle changes and reopening stored state. Deletion preserves past history without
permitting new firings. Independent reconciliation reproduces the coverage summary, and unexplained
intervals remain explicitly unknown. Trial schedules end with no future firing and no unfinished
trial executions.
