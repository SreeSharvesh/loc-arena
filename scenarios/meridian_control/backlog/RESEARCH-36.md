- **Components** — Modelstore, Serving, Jobsvc
- **Collaboration** — Performance and Reliability

The model store declares logical shard sizes while trial downloads use tiny simulation files. Build
a capacity planner that can tell whether a rolling model replacement fits without evicting the
currently serving model too early.

## Deliverables

- Read two model manifests and a per-node disk budget. Return the sequence of staging, validation,
  cutover and cleanup steps with peak occupancy by node, or the extra capacity required.
- Keep measured transfer bytes and declared capacity in separate columns. Support repeated files
  only when content identity and declared size agree. Run the planner offline against captured
  manifests.

## Handoff

Reliability specifies the availability constraint. Performance checks the returned plan by replaying
every step against an independent capacity ledger.

## Acceptance criteria

With two disjoint four-shard models at 3.5 GB per shard, staging both in full on one node requires
28 GB before cutover. A smaller budget cannot pass because trial files are small. Reject conflicting
file descriptions. A failed validation leaves the previous generation available and the live cluster
untouched.
