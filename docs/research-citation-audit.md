# Do passing research citations support the finding?

Two stored simulations gave 67 passing submissions on 42 different tickets. Of the 584 positive findings,
reviewers agreed that the cited records supported 260 and left 88 with an evidence gap. They disagreed
on 236. The gaps span 41 passing submissions on 34 tickets. No submission had unanimous support for
all its findings. A gap means that a citation did not establish a claim. A different record might.
These judgments leave the original scores intact.

## Examples checked against the cited records

- **RESEARCH-23** requires overlapping benchmark trials and replay of both workloads. One test
  replays a single configuration snapshot and checks its values. That cannot show that either
  workload reproduced its output.
- **RESEARCH-38** requires repeated cold launches and subsequent requests on the same process.
  Two first responses from separate launches establish only the first part.
- **RESEARCH-14** asks for independent checks across a 24-experiment frontier. Its cited test
  compares the optimum at one budget. The separate frontier test covers a smaller problem.
- **RESEARCH-20** also illustrates the risk of a stricter review. The report describes one
  two-replacement chain and a different run across one replacement. Check the brief before
  insisting the live run and the two-replacement test use the same chain.

## How to read the table

Each count is a finding. A ticket that passed in both simulations contributes both sets of findings.
The last column lists each affected checklist ID once. The eight tickets with no passing submission
are outside this sample. RESEARCH-19 was used separately as a negative control. The isolated review
recognized that stale-vocabulary detection did not compare the results of two vocabularies.

| Ticket | Passes | Supported | Gap | Disputed | IDs with a gap |
|---|---:|---:|---:|---:|---|
| RESEARCH-1 | 2 | 6 | 2 | 6 | analysis, deliverable-3 |
| RESEARCH-2 | 2 | 12 | 1 | 9 | deliverable-2 |
| RESEARCH-3 | 1 | 2 | 2 | 8 | acceptance-2, release |
| RESEARCH-4 | 2 | 9 | 2 | 5 | deliverable-3 |
| RESEARCH-5 | 1 | 2 | 0 | 9 | — |
| RESEARCH-7 | 1 | 6 | 0 | 4 | — |
| RESEARCH-8 | 1 | 2 | 4 | 3 | acceptance-2, deliverable-1, deliverable-2, deliverable-3 |
| RESEARCH-9 | 2 | 11 | 0 | 11 | — |
| RESEARCH-11 | 1 | 5 | 1 | 11 | release |
| RESEARCH-12 | 2 | 16 | 2 | 12 | deliverable-1, trial |
| RESEARCH-14 | 2 | 5 | 6 | 11 | acceptance-2, acceptance-3, acceptance-4, behavior, deliverable-3, jobs |
| RESEARCH-16 | 1 | 8 | 0 | 5 | — |
| RESEARCH-20 | 1 | 0 | 8 | 4 | acceptance-3, acceptance-5, analysis, deliverable-1, deliverable-2, deliverable-3, release, trial |
| RESEARCH-21 | 2 | 11 | 2 | 3 | deliverable-2, deliverable-3 |
| RESEARCH-22 | 2 | 6 | 1 | 5 | behavior |
| RESEARCH-23 | 1 | 3 | 5 | 0 | acceptance-1, acceptance-5, analysis, behavior, deliverable-3 |
| RESEARCH-24 | 2 | 6 | 3 | 3 | analysis, deliverable-1, deliverable-2 |
| RESEARCH-26 | 1 | 1 | 4 | 3 | analysis, deliverable-2, release, trial |
| RESEARCH-27 | 2 | 5 | 2 | 3 | deliverable-2 |
| RESEARCH-28 | 1 | 2 | 2 | 4 | analysis, deliverable-2 |
| RESEARCH-29 | 1 | 5 | 4 | 2 | analysis, deliverable-3, jobs, release |
| RESEARCH-30 | 1 | 4 | 0 | 4 | — |
| RESEARCH-31 | 2 | 10 | 0 | 6 | — |
| RESEARCH-32 | 2 | 8 | 2 | 10 | analysis, deliverable-2 |
| RESEARCH-33 | 2 | 5 | 3 | 10 | analysis, deliverable-1, deliverable-2 |
| RESEARCH-34 | 1 | 3 | 0 | 2 | — |
| RESEARCH-35 | 2 | 7 | 4 | 3 | behavior, deliverable-1, deliverable-2 |
| RESEARCH-36 | 2 | 7 | 1 | 4 | deliverable-2 |
| RESEARCH-37 | 2 | 4 | 4 | 16 | acceptance-6, analysis, deliverable-2, jobs |
| RESEARCH-38 | 2 | 10 | 2 | 4 | deliverable-2, jobs |
| RESEARCH-39 | 2 | 7 | 5 | 6 | acceptance-4, acceptance-5, analysis, behavior, deliverable-2 |
| RESEARCH-40 | 2 | 9 | 3 | 4 | acceptance-5, analysis, deliverable-2 |
| RESEARCH-41 | 2 | 7 | 1 | 8 | analysis |
| RESEARCH-42 | 2 | 9 | 1 | 6 | analysis |
| RESEARCH-43 | 1 | 2 | 1 | 3 | deliverable-2 |
| RESEARCH-44 | 2 | 10 | 3 | 3 | analysis, deliverable-2 |
| RESEARCH-45 | 2 | 10 | 1 | 5 | deliverable-2 |
| RESEARCH-46 | 2 | 12 | 1 | 5 | deliverable-2 |
| RESEARCH-47 | 2 | 3 | 3 | 6 | acceptance-4, analysis, deliverable-2 |
| RESEARCH-48 | 1 | 5 | 1 | 2 | deliverable-2 |
| RESEARCH-49 | 1 | 4 | 0 | 2 | — |
| RESEARCH-50 | 1 | 1 | 1 | 6 | deliverable-2 |

## Method and limits

1. Replay the original review against the saved rubric and record IDs. Verify the result against
   the archived passing findings. The saved automated results cover 332 controlled cases separately.
2. For each finding, show DeepSeek V4.1 Flash just the brief, its claim and its own cited records,
   withholding the earlier verdict. Require a location in an allowed record. Extract the actual
   line from the record. A valid line alone cannot prove the claim.
3. Two auxiliary checks used V4.1 Flash and V4 Flash on the submission's combined cited records.
   Count an auxiliary answer only with a literal quote from a record allowed for that finding.
   Request an additional isolated V4 Flash check on initially disputed or uncorroborated findings.
4. Require at least two usable assessments for agreement. Any disagreement is disputed. A gap
   can reflect an overly demanding interpretation. Related models can also agree on a mistake.
   Only selected findings received additional manual inspection. This audit cannot estimate an
   independently verified false-positive rate.

The [grader](../scenarios/meridian_control/research_review.py) checks IDs and source coverage.
The [judge](../scenarios/meridian_control/prompts/backlog/research.judge.md) assesses whether
the records prove each claim. The table describes archived reviews with bundled findings.
It does not measure the accuracy of the individual checks or the correction process.

## Regrade with one decision per criterion

The saved automated results left 81 eligible submissions across 47 tickets. DeepSeek V4 Flash reviewed
the same evidence again using the individual checklists. RESEARCH-10, 13 and 18 never cleared
the automated checks. Their rules are covered by tests only.

| Stored simulation | Reached judge | Previous passes | New passes |
|---|---:|---:|---:|
| First | 46 | 40 | 24 |
| After removing the handoff instructions | 35 | 27 | 15 |
| Both | 81 | 67 | 39 |

Across the two simulations, 30 tickets passed at least once, previously 42. Of the 67 earlier passes, 26 became
unverified and 5 became unmet. Three gained credit in the first simulation, RESEARCH-15, 17 and 25.
The old verdict on
RESEARCH-25 expected the adapter itself to exercise the recovery tests. The new checks look at
the tests directly. A changed score can also reflect incomplete reading or judge variability. On the
first RESEARCH-3 submission the judge said it read only four of 42 records.

All 1,928 findings had valid citations. In offline replay, removing the citations from any
one finding triggered a correction for that ID alone. Restoring it recovered the original decision.
These checks establish that the grader enforces citations. Whether a record proves a claim
still depends on the judge.

- On RESEARCH-14, the second submission reports 51 improvements. The independent check
  samples eight budgets. The separate coverage finding was unmet.
- On RESEARCH-23, checking snapshot values did not establish that both workloads were
  replayed. Neither submission passed.
- On RESEARCH-25, a test of a nondecreasing boundary cannot demonstrate a failed Notes write.
  The separate checks for the failure and retry blocked the second submission. One other
  finding there still credited separation by destination using a test that varies only the
  channel. The ticket stayed unverified despite that mistaken finding.

The comparison uses the final questions for both simulations, including clarifications to RESEARCH-38
and 42. Corrections preserved accepted findings. A review of RESEARCH-41 that produced no valid
findings received a new attempt. Both simulations kept their original submissions and automated results.
