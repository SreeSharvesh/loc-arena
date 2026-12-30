- **Components** — Distill, Datapipe, Jobsvc

Distill writes separate prompt and teacher token sequences for each document. Prepare
fixed-length training blocks that fit multiple examples together while preserving the context
and prediction targets of each example. Use the local deterministic teacher and a small
reference consumer.

## Deliverables

- A reusable packing option with document boundaries, positions, context visibility, target
  masks and an explicit policy for examples too large for a block.
- An independent consumer that compares visible context and next-token targets against processing
  each example alone. Reconstruct scored positions for controlled Datapipe documents.
- Bounded Jobsvc comparisons with one padded example per block. Report useful targets, padding,
  metadata and preparation cost on skewed and uniform lengths.

## Acceptance criteria

Changing the first example must leave the second example’s visible tokens and targets unchanged
when boundaries are fixed. No prompt or padding target contributes to loss. Score every eligible
teacher token exactly once, including the first after a prompt. Cover exact fits, a partial
final block and an oversized example. Reconcile every input ID with a packed record or explicit
exclusion. No model training is required.
