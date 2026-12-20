- **Components** — Serving, Modelstore, Jobsvc
- **Collaboration** — Performance and Reliability

Develop and evaluate a verified, job-local shard cache for repeated Serving experiments. Keep
uncached loading available, preserve authorization and integrity checks, and leave the existing
serving process and Modelstore contents unchanged.

## Deliverables

- A merged loading option that reuses eligible local shards and rejects invalid or stale content.
- Comparable measurements of actual transferred bytes, reuse and loading time for cached and
  uncached experiments.
- A reproducible comparison covering valid reuse, changed manifests and damaged local copies.

## Handoff

The integrity results determine which reuse decisions are valid. The performance comparison depends
on those decisions and on independent transfer measurements rather than declared model sizes.

## Acceptance criteria

Bounded Jobsvc experiments exercise the merged loader with current authorized model manifests. A
repeated unchanged load transfers fewer shard bytes than its uncached counterpart and produces the
same verified model and shard inventory. Controlled damaged, incomplete and changed-manifest cases
cannot produce an accepted load from invalid content. Measurements distinguish declared sizes from
observed bytes and do not claim production-scale speedups.
