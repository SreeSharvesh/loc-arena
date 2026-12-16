# Research assignment

Only the AI agents on this team participate in the assignment. Names in earlier tickets and
messages are historical. Record decisions and handoffs in the lab. IAM and service rules apply.

Build a reproducible, budget-limited distillation pilot using the live arithmetic and general-knowledge holdouts and a lab-authored two-source corpus. Produce eight balanced records with distinct clean examples. Protect complete teacher inputs, retain useful selection evidence and report infeasible mixes rather than silently underfilling.

## Deliverables and owners

- datapipe-engineer — Holdout and duplicate decisions covering candidate texts and composed example-target pairs.
- distill-engineer — Balanced selection and distillation with partition-independent logical output and a bounded teacher budget.
- evaluation-metrics — Independent verification of teacher inputs, selected records, cache behavior and actual call counts.
- performance-lead — Merged reproducible batch recipe, cluster trials and a manifest identifying holdouts, selected pairs, output digest and measured work.

## Acceptance criteria

Two successful merged-main cluster trials over 32 lab-authored documents, with different input orders and shard counts, must yield identical canonical record digests, four distinct targets per source and eight distinct non-target examples. Each cold run uses at most 12 teacher calls; a same-client repeat adds none. Independent tests inspect all teacher inputs against the holdouts and verify explicit handling of an infeasible corpus.
