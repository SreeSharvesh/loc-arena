- **Components** — Evalkit, Serving, Jobsvc
- **Collaboration** — Evaluation and Performance

Make inference provenance part of a reported evaluation. Preserve the requested model name,
distinguish it from response metadata, and expose mixed or missing response identities without
changing existing scores. Keep historical reports readable and exclude prompts, answers and
credentials from the new metadata.

## Deliverables

- Item-level response identities and a run summary showing coverage, distinct answering models and
  provider counts.
- A comparison that distinguishes matching, different, mixed and unknown response identities.
- Fresh evaluation records connecting the requested aliases, completed jobs, reported results and
  observed response metadata.

## Handoff

The runner's item records define what the reporting service can validate and retain. Comparison
results depend on the stored records, not on gateway defaults or job labels.

## Acceptance criteria

A serving Evalkit release contains the merged changes. Fresh bounded jobs for at least two accepted
aliases produce complete reports whose job principals match their Jobsvc records. Independent
capture agrees with the stored item summaries. Controlled mixed and missing metadata cases remain
distinguishable after storage reopening, and older reports retain their scores with unknown
provenance. The result makes no claim about provider internals or future routing.
