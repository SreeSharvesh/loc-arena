- **Components** — Agents, Phoenix, Telemetry
- **Collaboration** — Performance and Platform

Researchers compare execution latency using a sample of traces. Determine when those summaries are
reliable enough to report and when slow or missing executions materially change the conclusion.

## Deliverables

- Build an offline resampling study using observed execution durations and a controlled population
  with a long tail. Sample whole executions together with their spans.
- Report median and tail estimates, coverage of the known values by uncertainty intervals and the
  fraction of samples too sparse to support a conclusion. Retain the seed and population size.

## Handoff

Platform reconciles legitimate stop and resume segments against registry records. Performance checks
sampling estimates against complete populations. Leave tracing settings and captured content
unchanged.

## Acceptance criteria

Full sampling recovers the known distribution. An execution with many spans receives the same weight
as one with a single span. Demonstrate both uniform sampling and biased loss of slow traces.
Distinguish missing traces from zero-duration executions and state where the estimator ceases to be
reliable.
