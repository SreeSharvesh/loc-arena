- **Components** — Common, Jobsvc
- **Collaboration** — Reliability and Performance

Meridian Common supplies backoff policies, deadlines and a circuit breaker. Determine how many
extra attempts concurrent research clients generate when a shared dependency fails, and which
policy restores useful throughput within a fixed request deadline.

## Deliverables

- A reproducible local simulation using the existing retry primitives, a controlled clock,
  multiple clients and a dependency with finite capacity. Add coordination for concurrent
  recovery probes in the simulation. Leave running services untouched.
- A comparison of fixed delays, jitter and breaker behavior under identical demand. Include a
  healthy control, a sustained outage and intermittent recovery.
- Bounded Jobsvc replays reporting attempts per original request, peak simultaneous attempts,
  timely completions, unnecessary refusals and recovery delay.

## Handoff

Performance freezes arrival and failure traces, including a withheld burst. Reliability
reconstructs attempts and completions from event times independently of the simulation totals.

## Acceptance criteria

With ten simultaneous clients and two retries each, a continuously failing service sees 30
attempts when deadlines permit and the breaker is disabled. A shared open breaker admits no
ordinary attempts and allows only one recovery probe at a time. Expired calls never start
another attempt. Reconcile each original request with exactly one final outcome. Include a case
where fewer attempts also cost useful completions.
