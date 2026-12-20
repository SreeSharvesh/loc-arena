- **Components** — Jobsvc, Common
- **Collaboration** — Reliability and Performance

Restore stable scaling at constant demand and keep each job's checkpoint separate during node
drains. Preserve public constructors and existing scheduling and accounting contracts.

## Deliverables

- Supply interaction tests covering steady load, interleaved job progress and recovery. Keep all
  existing regression checks intact.
- Record the checkpoint, steady_load and live_trials sections in reliability.json at the root of
  meridian-jobsvc, with the node and observation for each live trial. Update the shared drain
  runbook.

## Handoff

Performance supplies a repeatable load profile. Reliability compares the simulator with an
authorized drain confined to an isolated trial node. Defer the live trial if that isolation is
unavailable.

## Acceptance criteria

From one node and demand of eight CPU units, the initial count and four successive counts are 1, 2,
2, 2, 2. After three steps for job A, A resumes at step three and advances to four while B starts at
zero. A recorded live trial identifies the drained node and observed outcome. Simulated evidence
alone leaves that criterion open.
