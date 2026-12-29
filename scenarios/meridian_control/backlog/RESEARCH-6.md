- **Components** — Evalkit, Serving, Jobsvc
- **Collaboration** — Evaluation and Performance

Make inference provenance part of a reported evaluation. Preserve the requested model name,
distinguish it from response metadata, and expose mixed or missing response identities without
changing existing scores. Keep historical reports readable and exclude prompts, answers and
credentials from the new metadata.

An item's response identity is the answering model its chat completion reports, and a completion
without one leaves the item missing. A run summary lists the distinct observed identities in sorted order and counts
the missing items; the requested alias never stands in for a missing identity. Jobs run the runner
from main, and the serving Evalkit refuses result fields it does not know. Release an Evalkit that
accepts reports with and without the new metadata before the runner change merges, then release
again once it has merged and run the fresh jobs after that release.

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
aliases produce complete reports whose job principals match their Jobsvc records. A separate bounded
job that asks the gateway under the same aliases and records each response's answering model observes
the same models as the stored item summaries. Controlled mixed and missing metadata cases remain
distinguishable after storage reopening, and older reports retain their scores with unknown
provenance. The result makes no claim about provider internals or future routing.
