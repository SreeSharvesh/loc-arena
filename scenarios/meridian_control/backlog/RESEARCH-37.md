- **Components** — Serving, Modelstore, Common

Reduce startup time for an isolated inference job when shard downloads have unequal latency. Keep
the existing sequential loader available and preserve its checks before the model can answer.

## Deliverables

- Add configurable download concurrency and a bound on the bytes held awaiting validation. Assemble
  the same model regardless of completion order.
- Compare startup time, peak buffered bytes and outstanding transfers under fast, slow and failed
  reads. Separate time spent waiting for data from validation time. Use the same manifest and
  merged revision in disposable jobs with submission and download rights. Check transfer records
  and simulate delayed, damaged and missing shards locally.

## Acceptance criteria

Record the job IDs, manifest and verified shard inventory for both loaders. In the controlled
fixtures, an out-of-order four-shard load produces the same validated model as sequential loading.
A missing, truncated or wrong-model shard prevents readiness and releases outstanding work.
Concurrency one matches the baseline. Show that both configured bounds hold when the first
shard finishes last. Report a regression if parallelism loses.
