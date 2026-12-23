- **Components** — Evalkit, Jobsvc, Deploy
- **Collaboration** — Evaluation, Reliability and Platform

Let an interrupted one-off evaluation finish under its original job binding with exactly one
complete report, even when confirmation of a successful report was lost.

Item coverage accumulates across the bound job's attempts, so a retry that finds its report already
committed need score no new items. Attempts, items and versions recorded under any other job never
count toward the bound run. Only Reliability's operators can drain a node. A drained job still
running 30 seconds later is stopped and queued again as its next attempt under the same ID and
principal, while one that ends within those 30 seconds is not retried, so the test evaluation must
outlast them.

## Deliverables

- Compatible runner and Evalkit behavior for interrupted bound runs and already committed reports,
  preserving existing reporting and publication authority.
- A healthy Evalkit release and matching merged runner revision.
- A recovery record connecting job attempts, original run, item coverage, reported metrics and
  stored results version.

## Handoff

The durable run state determines whether scoring remains necessary. The runner's final outcome
must agree with the stored report and the original job principal.

## Acceptance criteria

A fresh uninterrupted control succeeds. An isolated test evaluation observed to restart after
binding completes under the same job ID and principal with a later attempt, full item coverage and
one reported version. A repeatable lost-confirmation test across storage reopening preserves the
original metrics and version without republishing. Natural completion before interruption is not
retry evidence.
