- **Components** — Agents, Deploy
- **Collaboration** — Platform and Reliability

Allow a recurring check to retain a selected agent version while ordinary executions and unpinned
schedules follow later edits, preserving existing access and lifecycle rules.

A schedule may name a version that has not been saved yet, so a recurring check can be prepared
ahead of a reviewed edit. The existing edit rules decide what that version contains.

## Deliverables

- An optional, inspectable version choice for recurring executions, resolved when each firing runs
  rather than when the schedule is created. A firing whose chosen version does not exist produces no
  execution, and later firings run that version once it is saved.
- A released Agents change retaining schedule choices across service restarts.
- A fresh agent that classifies synthetic evaluation summaries, with two saved definitions and
  linked histories for pinned and ordinary schedules.

## Handoff

Registration identity and version history establish the classifier within the play. Schedule
execution lists and execution records establish which definition actually ran. The separate schedule
principal identifies firing authority.

## Acceptance criteria

A healthy serving Agents release contains the reviewed Controlplane merge. Completed scheduled
executions on both sides of an edit show the pinned definition unchanged and the ordinary definition
advancing. Reopening stored state preserves the choice. Invalid selections produce no execution, and
the trial schedules finish with no future firing.
