- **Components** — Evalkit, Controlplane, Deploy

A published result contains a scoring error. Let an authorized publisher withdraw the affected
result while preserving its original report and an explanation for later comparisons.

## Deliverables

- Expose withdrawal through the evaluation service under its existing publication authority. Record
  the caller, time, reason and affected result version. Keep the original metrics available for
  inspection.
- Update leaderboard eligibility and make the distinction between reported, published and
  withdrawn results clear on both service interfaces. Rank equal scores by run ID in ascending
  order, so every read returns the same order. A refused withdrawal changes nothing. A corrected
  result requires a new run. Test an upgrade on a disposable board with published results and an
  unpublished report.

## Acceptance criteria

Withdrawing the leader changes the visible ranking and leaves the other scores intact. A second
delivery of the same withdrawal never creates a second event. A read-only caller cannot withdraw a
result. Restart preserves the reason and old report. A corrected run can enter the board without
reinstating the withdrawn one.
