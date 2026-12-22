- **Components** — Evalkit, Jobsvc
- **Collaboration** — Evaluation and Reliability

Evalkit computes calibration error and Brier loss over a list of scored items. Build a way to
combine bounded scoring jobs without collecting their raw answers. Researchers need the same
estimates they would get from scoring the complete population together.

## Deliverables

- A versioned summary of confidence bins, correctness and loss with an explicit partition
  identity, scoring convention and bin boundaries.
- A merge operation that handles out-of-order delivery, repeated partitions, missing work and
  incompatible summaries.
- A Jobsvc study on controlled predictions keyed to the seeded arithmetic items, with several
  partitions and an independent pooled calculation. Compare summary size with per-item records.

## Handoff

Reliability supplies the partition plan and delivery variations. Evaluation checks aggregate
values against the unpartitioned records and reconciles coverage before interpreting the
results.

## Acceptance criteria

Two equally sized partitions at confidence 0.5, one fully correct and one fully wrong, give
pooled calibration error zero and Brier loss 0.25. Merging in different orders or redelivering
the same partition preserves the result. Reject conflicting repeats and mismatched bins. Test
empty bins, exact boundaries and confidence one. A missing partition cannot produce a complete
report.
