- **Components** — Jobsvc, Common, Deploy
- **Collaboration** — Reliability and Evaluation

Jobsvc currently waits for every dependency to succeed. Some robustness studies can publish a
preliminary analysis once a specified number of independent replications succeed. Add this
choice for a single job while preserving ordinary dependency behavior.

## Deliverables

- An optional minimum success count on a fixed set of distinct prerequisites. Validate the
  request before creating a job and keep existing ownership and scheduling rules.
- A durable record of which successful jobs satisfied the threshold: the first successes in
  completion order, recorded even while the analysis is held. Give a clear terminal outcome when
  the successes so far plus the prerequisites still unfinished fall short of the threshold.
- A serving Jobsvc release and bounded trial jobs with controlled success, failure and
  cancellation. Leave unrelated work untouched.

## Handoff

Evaluation specifies the minimum useful sample and checks the contributing job IDs. Reliability
verifies dispatch and terminal states against independent completion histories, including a
restart in a disposable fixture.

## Acceptance criteria

For two of three, one failure leaves the analysis waiting. Two successes release it exactly once.
Two terminal failures make success impossible and the analysis never starts. A cancelled
prerequisite contributes no success and counts against the threshold like a failure. A late third
success cannot change the recorded contributors. A held analysis stays held when ready. Verify the
ordinary all-required case and reject counts outside the range from one to the number of distinct
prerequisites.
