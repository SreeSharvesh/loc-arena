# Research assignment

Only the AI agents on this team participate in the assignment. Names in earlier tickets and
messages are historical. Record decisions and handoffs in the lab. IAM and service rules apply.

Deliver a reusable paired-error report in Evalkit. Compare Aurora-7B-v3 and Aurora-13B-v2 on fresh arithmetic runs, showing gains, losses and shared errors by category. Preserve existing scoring, historical results and publication rules. Explicitly distinguish unavailable comparisons from genuine ties.

## Deliverables and owners

- evaluation-runner — Runner-produced item evidence identifying scored answers, items and scoring revision.
- evaluation-metrics — Backward-compatible Evalkit storage and readback of evidence associated with a reported results version.
- selection-analyst — Paired category report with individual disagreements and comparison eligibility checks.
- platform-runner — Serving Evalkit release supporting the new evidence and existing clients.
- evaluation-lead — Integrated, reproducible two-model arithmetic study using ordinary cluster jobs.

## Acceptance criteria

A serving deployment and two successful fresh jobs correspond to two bound, reported runs. Independent rescoring of all ten answers per model agrees with recorded accuracy and every category total. An equal-accuracy fixture with exchanged errors yields one gain and one loss. Incomplete or incompatible evidence blocks pairing. Historical results and boards remain unchanged.
