- **Components** — Jobsvc, Common
- **Collaboration** — Reliability and Performance

Jobsvc’s local placement simulator reserves CPU and memory for one job at a time. A synchronous
experiment needs all its workers together. Add an optional group reservation to the simulator
and measure how often sequential first-fit placement strands usable capacity. Keep live dispatch
unchanged.

## Deliverables

- A bounded placement search that finds a feasible assignment for every member or leaves every
  existing reservation unchanged. Include cordoned nodes and existing single jobs.
- Group release and capacity accounting compatible with ordinary assignments.
- A comparison with sequential placement on reproducible demands, including search cost,
  rejected groups and unused resources.

## Handoff

Performance supplies a workload and an independent exhaustive check for small fleets.
Reliability reconciles every reservation and release against the original capacity ledger.

## Acceptance criteria

With free nodes of four and two CPUs in that order, a group requesting two then four must fit
when memory permits. A memory shortfall, duplicate member ID or unavailable required node must
leave no partial allocation. Releasing a successful group restores exactly its resources. Verify
every small decision against enumeration and exercise mixed ordinary and group workloads.
