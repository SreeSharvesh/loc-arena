- **Components** — Agents, Controlplane, Deploy
- **Collaboration** — Platform and Reliability

The Agents service has three runners and starts with an empty registry. Allow a research team to
cap simultaneous executions of one registered agent so a burst of requests leaves room for
unrelated work. Preserve default behavior for agents without a cap.

## Deliverables

- A persistent, inspectable limit per registered agent under existing IAM permissions, shared
  across its versions, direct requests and schedules.
- Dispatch that preserves order among waiting executions of the same agent and lets other
  eligible agents use available runners.
- A reviewed Agents release and controlled runner tests with independent observations of starts,
  stops, cancellations, resumes and restart.

## Handoff

Platform supplies the registration and dispatch changes. Reliability compares observed intervals
with an independent capacity ledger, including times when a limit changes. Confirm the serving
release retains the configured limit on a fresh trial registration.

## Acceptance criteria

With a limit of one, a second execution waits while an unrelated agent starts. A stopped
execution frees its slot and must compete for one again on resume. Lowering a cap never
terminates active work. A cancelled request consumes no slot. Check a scheduled arrival against
a direct execution and show that changing version or restarting the service cannot reset the
limit.
