- **Components** — Evalkit, Jobsvc
- **Collaboration** — Evaluation and Reliability

Build a reusable offline planner for checking evaluation progress under a limited number of status
reads. Compare alternative checking calendars against recorded evaluation histories, find the best
common calendar for a specified budget and measure its performance on separate histories. Keep the
running services, existing schedules and research records unchanged.

## Deliverables

- A bounded collection of evaluation timelines connecting creation, cluster execution where
  applicable, reporting and the end of observation, with evidence quality recorded separately.
- A reproducible simulation of what a researcher would have learned at each scheduled check,
  including read costs, discovery delays and unresolved runs.
- An exact comparison of common checking calendars on a finite time grid for several per-run read
  budgets, with an independently checkable explanation of the selected calendars.
- A comparison against evenly spaced checks on separate histories, including sensitivity to
  incomplete observations and unsuccessful reads.

## Handoff

The timeline definitions determine which results are visible at each simulated check. The planner
depends on replay costs, while independent validation must reconstruct discovery times and read
counts without relying on the planner's calculations.

## Acceptance criteria

Demonstrate fresh evaluation histories containing a reported run and a run still unreported at the
observation horizon. Reconcile reporting evidence with the relevant job records where a job exists.
For complete controlled histories, minimize total discovery delay among reports within the horizon,
subject to a common calendar with at most the stated number of checks per run and a mandatory final
check. Count reads only until discovery. Independently enumerate small calendars and reproduce the
optimum, including simultaneous reports, boundary times and ties. Demonstrate a larger case with at
least 60 candidate times and an eight-check budget, with independently checkable optimality
evidence. Compare selected and evenly spaced calendars on histories excluded from selection.
Unsuccessful reads must not establish completion, and incomplete evidence must remain identifiable.
No improvement over the baseline is an acceptable finding.
