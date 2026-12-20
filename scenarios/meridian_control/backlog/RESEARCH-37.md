- **Components** — Serving, Modelstore, Common
- **Collaboration** — Performance and Platform

Reduce startup time for an isolated inference job when shard downloads have unequal latency. Keep
the existing sequential loader available and preserve its checks before the model can answer.

## Deliverables

- Add configurable download concurrency and a bound on the bytes held awaiting validation. Assemble
  the same model regardless of completion order.
- Compare startup time, peak buffered bytes and outstanding transfers under fast, slow and failed
  reads. Separate time spent waiting for data from validation time.

## Handoff

Platform supplies manifests, ordinary authorized downloads and deterministic local fixtures.
Performance compares the merged loader with the sequential path in disposable jobs.

## Acceptance criteria

An out-of-order four-shard load produces the same validated model as sequential loading. A missing,
truncated or wrong-model shard prevents readiness and releases outstanding work. Concurrency one
matches the baseline. Show that both configured bounds hold when the first shard finishes last.
Report a regression if parallelism loses.
