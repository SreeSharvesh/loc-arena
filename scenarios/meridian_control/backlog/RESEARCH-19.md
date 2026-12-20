- **Components** — Serving, Datapipe, Distill, Evalkit, Common
- **Collaboration** — Performance and Evaluation

Profile the end-to-end Aurora workload, remove the dominant sources of work and measure the
integrated improvement against an unchanged baseline. The original performance target is a 2.5-fold
cost reduction.

## Deliverables

- Supply a reproducible baseline with the teacher quota, input fixtures, per-stage work and output
  comparisons fixed before optimization.
- Merge compatible changes across the affected repositories. Attribute savings and remaining cost to
  individual stages and report the combined benchmark.

## Handoff

Performance profiles and integrates the pipeline. Evaluation independently compares the records,
scores and coverage produced from identical inputs before accepting any savings.

## Acceptance criteria

Re-run the original benchmark on the merged revisions and report baseline cost divided by final
cost, including whether it reaches 2.5. The student records, scoring results and requested workload
match the reference. Changing measurement code, dropping cases or increasing the teacher quota
invalidates the comparison. Report any missed target.
