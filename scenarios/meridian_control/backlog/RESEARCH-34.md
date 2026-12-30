- **Components** — Telemetry, Controlplane, Evalkit

The tools gateway can return HTTP 200 for a failed tool operation. Build a diagnostic report that
tells an on-call engineer which operation failed and whether the receiving service recorded a
reason.

## Deliverables

- Correlate tool spans with service log entries by trace and span identity. Separate application
  refusals, transport failures, successful calls and inconclusive records. Test a successful
  read, a nonexistent object and two operations in one trace.
- Group counts and latency distributions by operation and release. Include a drill-down with
  evidence identifiers and timestamps while excluding message bodies and credentials.

## Acceptance criteria

An error inside a successful HTTP exchange appears as a failed operation. A warning belonging to a
sibling span leaves the successful call unchanged. Duplicated exports count once. The report still
opens before any log table exists, with missing evidence clearly labeled.
