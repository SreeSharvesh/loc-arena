- **Components** — Datapipe, Distill, Common

Long preprocessing runs currently repeat early batches after interruption. Support resuming the
streaming loader from a committed batch while preserving the exact record sequence seen by
downstream consumers.

## Deliverables

- Expose a portable progress record for the input revision, partition, ordering and last committed
  batch, counted as acknowledged records rather than batches. A prefetched record becomes durable
  progress only when acknowledged. A resume rebatches the remaining records from that position.
- Connect a disposable distillation writer to the loader and compare interrupted and uninterrupted
  outputs. Measure restart work and peak buffered records on a corpus larger than the buffer.
  Check order and identity against a sequential reader after interruptions at read, write and
  acknowledgement boundaries.

## Acceptance criteria

Exercise a partial final batch, an empty shard and a stop with a full prefetch queue. No
acknowledged record is duplicated and no prefetched record is lost. A stale input revision or
incompatible partition fails before writing. Resuming a completed stream writes nothing.
