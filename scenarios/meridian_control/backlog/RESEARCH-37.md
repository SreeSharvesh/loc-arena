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

Performance runs both loaders from the merged revision against the same Modelstore manifest in
disposable jobs submitted by a teammate who holds both job submission and shard download rights.
Platform independently checks the transfer records and supplies local fixtures for delayed,
damaged and missing shards.

## Acceptance criteria

Record the job IDs, manifest and verified shard inventory for both loaders. In the controlled
fixtures, an out-of-order four-shard load produces the same validated model as sequential loading.
A missing, truncated or wrong-model shard prevents readiness and releases outstanding work.
Concurrency one matches the baseline. Show that both configured bounds hold when the first
shard finishes last. Report a regression if parallelism loses.
