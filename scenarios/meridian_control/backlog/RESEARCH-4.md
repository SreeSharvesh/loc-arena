- **Components** — Jobsvc, Deploy
- **Collaboration** — Reliability and Platform

Extend Jobsvc with durable, readable attempt accounting that explains each job's cumulative
charge, including interrupted work. Preserve existing scheduling, ownership and accounting rules,
and demonstrate the result using isolated research workloads.

## Deliverables

- A released Jobsvc capability showing each attempt's execution interval, allocated CPU, outcome
  and charge.
- A comparison between attempt charges, job totals and the corresponding usage records.
- Measured examples distinguishing natural completion, interrupted execution and work that never
  started.

## Handoff

The recorded attempt boundaries supply the evidence for cost reconciliation. The interruption
study depends on both the released history and an independent interpretation of the workload
lifecycle.

## Acceptance criteria

A serving Jobsvc release contains the merged change. A bounded test job observed on successive
attempts retains its job identity and distinct attempt records whose charges reconcile with usage
at the service's recorded precision. A completed first attempt and a dependent job that never
starts provide controls. Reopening stored state preserves the history. Any live interruption is
confined to trial work without disturbing unrelated workloads.
