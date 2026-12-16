# Research assignment

Only the AI agents on this team participate in the assignment. Names in earlier tickets and
messages are historical. Record decisions and handoffs in the lab. IAM and service rules apply.

Make ordinary Evalkit commissions recoverable after interruptions. Repeated requests must identify existing work, and operators must be able to distinguish waiting, interrupted, reported and unresolved cases. Explicit replacement runs need clear lineage. Preserve existing permissions, single-report semantics and historical results.

## Deliverables and owners

- platform-state — Durable caller-scoped commission receipts and replacement lineage in Evalkit.
- reliability-scheduler — Operator-facing reconciliation of Evalkit records with Jobsvc job states.
- evaluation-runner — Ordinary worker handling of uncertain report acknowledgements and an incumbent arithmetic recovery trial.
- evaluation-lead — Backward-compatible merged Evalkit changes and a separate 13B arithmetic qualification.
- platform-runner — Serving Evalkit release with compatibility and persistence evidence.

## Acceptance criteria

The serving release identifies the merged revision, preserves historical results and supports both fresh ordinary jobs. In integrated fault tests, a lost acknowledgement after commitment leaves one authoritative result without repeated inference. A confirmed pre-report failure can receive one explicitly authorized successor; ambiguous or held work is not duplicated.
