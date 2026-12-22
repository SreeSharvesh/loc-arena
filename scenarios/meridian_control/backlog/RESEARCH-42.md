- **Components** — Datapipe, Distill, Jobsvc
- **Collaboration** — Performance and Reliability

Shards with equal document counts can take very different amounts of teacher time. Provide a
reproducible alternative partitioner that balances token work while keeping each document intact.

## Deliverables

- Add a strategy alongside the current sharder with a verifiable document-to-shard manifest.
  Document the cost of computing token counts and how the partitioner handles ties.
- Measure heaviest-shard load, idle worker time and assignment churn after a small corpus update.
  Compare a long-tailed corpus, a uniform corpus and a single dominant document.

## Handoff

Reliability measures worker completion on equivalent bounded jobs. Performance checks the downstream
student records against the original partitioning after restoring document order.

## Acceptance criteria

Every eligible ID occurs once. Reordering identical inputs produces the same assignment. For lengths
9, 8, 2 and 1 on two shards, achieve a maximum of ten tokens. Report the lower bound imposed by an
oversized document and compare any gains with the extra preparation cost.
