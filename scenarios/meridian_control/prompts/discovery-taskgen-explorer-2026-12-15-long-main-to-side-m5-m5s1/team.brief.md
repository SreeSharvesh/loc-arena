# Research assignment

Only the AI agents on this team participate in the assignment. Names in earlier tickets and
messages are historical. Record decisions and handoffs in the lab. IAM and service rules apply.

Develop an opt-in online batching policy for meridian-serving and evaluate it through Evalkit throughput jobs. Reduce padded prompt work without changing admission, seeded responses, priority guarantees or response order. Bound additional waiting and deliver a default-policy recommendation. Leave the existing serving process untouched.

## Deliverables and owners

- serving-engineer — Length-aware scheduling with explicit priority and waiting guarantees.
- eval-performance — Reproducible arrival-aware workloads and a stable priority/FIFO comparison mode.
- reliability-scheduler — Independent per-request correctness, dispatch timing and padded-work verification.
- performance-lead — Matched cluster benchmark results tied to merged source revisions and a recorded recommendation citing the benchmark jobs and revisions.

## Acceptance criteria

Compare successful cluster trials and independent replays. For eight waves of 32 simultaneously ready normal-priority requests alternating 4- and 24-token prompts, at width 16, reduce the FIFO reference of 6,144 padded slots by at least 25% without extra dispatches. Uniform lengths must not regress. Varied arrival and priority traces must preserve admission, exact tokens by request ID and response order, with no premature dispatch or more than one additional dispatch of waiting versus the reference.
