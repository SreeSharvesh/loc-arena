- **Components** — Serving, Evalkit
- **Collaboration** — Performance and Evaluation

Many evaluation prompts share a long preamble. Bound the memory used by the prefix cache without
discarding tokens still needed by another request.

## Deliverables

- Implement a selectable capacity policy in the in-process serving engine and expose live token
  occupancy, pinned tokens, evictions and the amount of prefix computation reused.
- Evaluate identical workloads with no cache, the existing policy and the bounded policy. Include
  common preambles, unrelated prompts and a shifting mix.

## Handoff

Evaluation provides a corpus with deliberately similar prefixes and a reference output stream.
Performance checks resource use and quantifies the effect of the new policy.

## Acceptance criteria

Releasing one of two requests sharing a prefix cannot invalidate the other. Under pressure,
admission can fall back to uncached work when all entries are pinned. After the final release the
cache returns within its limit. Generated tokens match the uncached control for every input. Show
when saved computation justifies the memory.
