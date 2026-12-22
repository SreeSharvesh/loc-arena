- **Components** — Serving, Jobsvc, Modelstore, Telemetry
- **Collaboration** — Performance and Reliability

A researcher saw a fast health check after a long wait for the first response. Split that wait into
queue delay, process startup, model preparation and first inference so the team can decide where to
invest.

## Deliverables

- Add timing events to the trial serving process and a client that combines those events with job
  transitions and client observations. Keep model identifiers and release information with each
  measurement.
- Measure repeated cold launches and subsequent requests on the same process. Preserve incomplete
  samples and report clock uncertainty rather than silently discarding slow runs.

## Handoff

Reliability establishes job boundaries. Performance checks first-response timing against client
measurements and validates the breakdown using injected delays in a local harness.

## Acceptance criteria

A slow download increases model preparation time. A delayed first request after readiness changes
the idle interval alone. Failed loads produce no successful time to first answer. Reported intervals
reconcile with elapsed time within a declared tolerance. Health status alone never establishes that
a model answered.
