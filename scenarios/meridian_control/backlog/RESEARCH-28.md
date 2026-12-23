- **Components** — Evalkit, Deploy, Jobsvc
- **Collaboration** — Evaluation and Reliability

Jobs can begin with one checkout and report to a service that has since restarted on a newer
revision. Detect incompatible changes to the evaluation contract before an ordinary rollout.

## Deliverables

- Build an executable compatibility suite covering the runner's reads, job binding and final report.
  Keep requests and expected outcomes for a known previous client independently of the release
  candidate.
- Exercise both client generations against current and candidate service revisions on disposable
  state. Produce a compatibility matrix identifying the first broken operation and its effect on
  stored results.

## Handoff

Reliability provides identifiable service revisions and verifies readiness after restart. Evaluation
supplies the old client and checks the reports stored by each version.

## Acceptance criteria

A run created before the restart finishes once with the same bound job. An incompatible required
field in a local negative control is detected even when health is green. Invalid reports leave the
original results intact. A missing revision or unexecuted combination is explicitly untested.
