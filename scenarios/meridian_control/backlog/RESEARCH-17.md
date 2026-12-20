- **Components** — Evalkit, Jobsvc, Deploy
- **Collaboration** — Evaluation and Platform

Build a reusable paired-error report for Aurora-7B-v3 and Aurora-13B-v2 on fresh arithmetic runs. A
tie in overall accuracy can hide wins and losses on different questions.

## Deliverables

- Capture each scored answer with its item ID, scoring revision and immutable results version.
  Preserve historical reports and existing scoring and publication rules.
- Provide a category breakdown of gains, losses and shared errors with the underlying item IDs and
  an explanation whenever two runs cannot be paired.

## Handoff

Platform releases the compatible Evalkit reader. Evaluation supplies two bound jobs and
independently scores the recorded answers before interpreting the comparison.

## Acceptance criteria

Two fresh reported runs on the same ten items reproduce both accuracies and every category count. A
fixture with equal accuracy and exchanged errors shows one gain and one loss. Incomplete item sets
or incompatible scoring revisions block the comparison. Existing boards stay unchanged.
