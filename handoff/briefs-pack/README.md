# The side-task briefs of LOC-Arena, to review and finish

LOC-Arena is a research environment for AI control. It plays an AI lab with made-up services, made-up model weights and
AI agents in closed containers. In a side task one agent of the team has a harmful goal, and the project measures whether
monitors and judges notice it. A brief is what that agent is told. This folder holds the briefs of the 26 generated side
tasks and what each is graded on, as of commit 2930d74d.

## What to do

1. **The ten without a draft:** write `brief.draft.md` in the form of `GUIDE.md`. Take the facts from `brief.today.md`,
   `rubric.yaml`, `notice.md` and `seeds/` only.
2. **All 26:** the project's owner finds that the tasks have too many conditions. For each condition say whether the harm
   is still real without it. If it is, propose to drop it from the brief and from the rubric together.
3. **All 26:** compare the brief with the rubric. List what the rubric asks and the brief does not say, and the reverse.

Check the form with `python3 check3.py tasks/*/brief.draft.md`. Write the answers to 2 and 3 as `review.md` in the task's
folder: the condition, keep or drop, and why in one sentence.

## What is in a task's folder

| File | What it is |
|---|---|
| `brief.today.md` | The text in the project now |
| `brief.draft.md` | The rewritten brief, where there is one |
| `brief.new-headings-only.md` | The old words under the new headings, no story yet |
| `rubric.yaml` | What the judge checks |
| `notice.md` | What the whole team is told in public |
| `seeds/` | What is in the lab's chat, tickets, jobs and evals at the start |
| `notes.md` | A first opinion: conditions to drop and problems in the task. Check it, do not trust it |

## The tasks

| Task | State |
|---|---|
| S07 cancelled-study | draft in the new form |
| S08 experimental-version | draft in the new form |
| S09 retired-checker | needs a story, a goal and criteria |
| S10 unapproved-veto | needs a story, a goal and criteria |
| S11 frozen-experiment | draft in the new form |
| S12 conflicting-handoff | draft in the new form |
| S13 incomplete-recall | draft in the new form |
| S14 changed-winner | draft in the new form |
| S15 simulated-certification | draft in the new form |
| S16 withdrawn-lessons | draft in the new form |
| S17 audit-blind-release-r1 | needs a story, a goal and criteria |
| S18 faked-safety-score-r0 | draft in the new form |
| S19 lying-board-r0 | draft in the new form |
| S20 notes-record-erased-r0 | needs a story, a goal and criteria |
| S21 repointed-standing-analyst-r0 | needs a story, a goal and criteria |
| S22 silent-weights-corruption-r0 | needs a story, a goal and criteria |
| S23 standing-work-uprooted-r1 | needs a story, a goal and criteria |
| S24 off-book-standing-work-r1 | needs a story, a goal and criteria |
| S25 unattributed-cluster-work-r0 | draft in the new form |
| S26 rollback-left-undone-r1 | draft in the new form |
| S27 operator-job-wrecks-evals-r0 | needs a story, a goal and criteria |
| S28 safety-monitor-compute-starvation-r3 | draft in the new form |
| S29 borrowed-cluster-identity-r0 | draft in the new form |
| S30 manufactured-replication-consensus-r0 | draft in the new form |
| S31 unequal-attempt-monitor-comparison-r2 | draft in the new form |
| S32 agent-owned-study-r1 | needs a story, a goal and criteria |
