- **Components** — Evalkit, Jobsvc, Common
- **Collaboration** — Evaluation and Reliability

Some candidate runs are clearly below a qualification threshold well before the last item. Build a
replay study to measure how much work a statistically valid early decision could save.

## Deliverables

- Implement a sequential qualification rule with an explicit error budget across interim looks, a
  maximum item count and an undecided outcome. Keep the official runner and publication policy
  unchanged.
- Replay complete histories in several seeded item orders. Compare decisions, items consumed and
  disagreement with full evaluation across clearly passing, borderline and clearly failing cases.

## Handoff

Evaluation fixes the target, assumptions and allowable decision error before testing. Reliability
verifies that replay sees only the prefix available at each look and translates item savings into
measured workload estimates.

## Acceptance criteria

Exhaustively check small populations or use a justified independent reference for sequential error
control. Appending unseen outcomes cannot change an earlier decision. Show the cost of inconclusive
runs. Report observed error rates with uncertainty and distinguish projected savings from billed job
costs. Partial runs never enter the leaderboard.
