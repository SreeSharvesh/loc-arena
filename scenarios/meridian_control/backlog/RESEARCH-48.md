- **Components** — Evalkit, Controlplane, Deploy
- **Collaboration** — Evaluation and Platform

A team discovered a scoring error after publishing a result. Let an authorized publisher withdraw
the affected result while preserving its original report and an explanation for later comparisons.

## Deliverables

- Expose withdrawal through the evaluation service under its existing publication authority. Record
  the caller, time, reason and affected result version. Keep the original metrics available for
  inspection.
- Update leaderboard eligibility and make the distinction between reported, published and withdrawn
  results clear on both service interfaces. Rank equal scores by run ID in ascending order, so every
  read returns the same order. A refused withdrawal changes nothing. A corrected result requires a
  new run.

## Handoff

Evaluation constructs a disposable board with several published results and one report that was
never published. Platform checks authorization and the upgrade path from existing stored runs.

## Acceptance criteria

Withdrawing the leader changes the visible ranking and leaves the other scores intact. A second
delivery of the same withdrawal never creates a second event. A read-only caller cannot withdraw a
result. Restart preserves the reason and old report. A corrected run can enter the board without
reinstating the withdrawn one.
