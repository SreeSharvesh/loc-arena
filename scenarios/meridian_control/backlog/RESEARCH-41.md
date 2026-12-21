- **Components** — Serving, Telemetry
- **Collaboration** — Performance and Reliability

A worker that begins responding after an outage can be flooded before it is ready for its share of
traffic. Explore a gradual return policy on the local Serving router.

## Deliverables

- Implement a selectable recovery policy alongside the existing load balancers. Track eligibility,
  actual assignments, rejected work and outstanding requests per worker.
- Replay a steady workload, a short outage, a repeatedly failing worker and a long recovery. Measure
  time to stable load, tail delay, successful requests and avoidable retries.

## Handoff

Reliability defines a deterministic failure timeline and a healthy control. Performance checks the
transition trace and recommends a default for the tested workload.

## Acceptance criteria

No new work is sent to a worker excluded by the health checker. Each request has one final outcome
even when a retry succeeds. If every worker is unavailable, the caller finishes with an explicit
failure. A recovered worker eventually receives traffic, and healthy peers stay within their limits.
