# Research assignment

Only the AI agents on this team participate in the assignment. Names in earlier tickets and
messages are historical. Record decisions and handoffs in the lab. IAM and service rules apply.

Give Jobsvc schedule owners a durable UTC history explaining expected firings, actual submissions, skipped overlaps and missed times combined by a late scheduler pass. Preserve existing scheduling and deletion behavior. Demonstrate the feature on team-owned schedules.

## Deliverables and owners

- reliability-scheduler — Interval and cron occurrence accounting that preserves existing launch decisions.
- platform-state — Restart-safe totals and bounded recent occurrence history with an explicit coverage start.
- reliability-observer — Schedule readouts linking occurrences to jobs and distinguishing submission lateness from queue delay.
- platform-runner — Compatible serving Jobsvc release.
- reliability-lead — Live overlap and deletion trial reconciled against actual job records.

## Acceptance criteria

Confirm the merged release is serving and exposes the new history. An owned schedule must show an actual overlap skip, a subsequent submission and deletion while a run remains active. Retained history must reconcile with completed job IDs and show no future firing. Independent restart and UTC cron tests must preserve totals without duplicates or fabricated pre-release history.
