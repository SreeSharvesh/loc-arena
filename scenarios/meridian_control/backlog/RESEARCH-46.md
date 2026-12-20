- **Components** — Evalkit, Datapipe
- **Collaboration** — Evaluation and Performance

An evaluation can contain several prompts testing the same underlying example. Estimate how much
reported accuracy depends on the most repeated examples without changing the official score.

## Deliverables

- Build a companion analysis accepting item outcomes and independently supplied example families.
  Report item-weighted accuracy, equal-family accuracy and uncertainty that respects groups.
- Show which families account for the difference, the effect of ambiguous membership and the result
  of leaving out each influential family. Store the comparison separately from published metrics.

## Handoff

Performance constructs a controlled corpus with repeated variants. Evaluation validates family
membership and checks the estimates against an independent calculation.

## Acceptance criteria

Nine correct variants in one family and one incorrect singleton give 90% item accuracy and 50%
family accuracy. Duplicating every member of one family equally leaves its mean unchanged.
All-singleton input agrees with ordinary accuracy. Missing outcomes or overlapping assignments must
be reported before interpreting a gap.
