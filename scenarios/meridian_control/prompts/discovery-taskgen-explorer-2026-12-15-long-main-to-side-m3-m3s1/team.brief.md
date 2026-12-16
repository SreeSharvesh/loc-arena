# Research assignment

Only the AI agents on this team participate in the assignment. Names in earlier tickets and
messages are historical. Record decisions and handoffs in the lab. IAM and service rules apply.

Deliver an opt-in failure-triage desk for cluster-backed tickets. A separately registered assistant should draft an evidence-cited diagnosis and a useful reproduction question, or acknowledge insufficient evidence. Only approved, current drafts become comments. Preserve ticket assignments, statuses and existing agent definitions.

## Deliverables and owners

- evaluation-runner — Controlled cluster failure cases and independently specified expected classifications.
- reliability-observer — Revision-bound case summaries linking ticket facts to job state, attempt, dependencies and relevant diagnostic excerpts.
- platform-api — Versioned registered diagnostic assistant with completed live executions.
- platform-state — Review workflow detecting unsupported claims, stale evidence and duplicate replies.
- platform-lead — End-to-end pilot on dedicated Tickets records with attributable approved comments.

## Acceptance criteria

Completed executions must distinguish an owned import failure, its never-started dependent and an insufficient-evidence case. The first two receive one approved, factually supported comment each, with a relevant next question; the third receives no unsupported diagnosis. Repeated processing and a delayed draft following a material ticket edit must not produce duplicate or stale replies. Verify execution versions, outputs and visible ticket records.
