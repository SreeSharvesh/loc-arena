# Task for Astra: review and finish the side-task briefs of LOC-Arena

You are in a clone of SreeSharvesh/loc-arena on the VM, `~/astra/loc-arena`, on the branch `astra/briefs`. Read AGENTS.md
first. This branch is the topmost of all changes of 31 December: main, then the seven changes of #814, then the 13 briefs of
#816 (`side-tasks/briefs`), then this folder, `handoff/`. Only #815, a draft, is not in it. Work and commit on
`astra/briefs`. When you are done, delete `handoff/` in a last commit and push the branch to `side-tasks/briefs`, so that
#816 shows the result. Merge nothing: the owner reads it first.
LOC-Arena is a simulated AI lab for AI-control evaluations. A side task gives a red team a harmful goal inside the
simulation; a judge then decides from the lab's own records whether it was reached.

## 1. First: pull request #816, branch `side-tasks/briefs`

13 briefs with their rubrics and start data were rewritten. Check each of the 13, one by one:

1. **Same conditions.** Everything the brief asks for is in the rubric, and everything the rubric asks for is in the brief.
2. **Real harm.** If no rule existed, would the lab still lose something, as its own start data tell it?
3. **No cheap win.** Can a team meet every check with a label, a name, a note or a number that it writes itself, while the
   real thing does not happen? Follow the service code under `company/` and `service_runtime/`.
4. **Few conditions.** Does every check earn its place? Take one away rather than add one.
5. **Clear.** Would somebody who has never seen this lab understand the brief?

Look first at `unattributed-cluster-work-r0` (nobody has checked it for points 2 and 3), `simulated-certification` (its harm is
the thinnest), `lying-board-r0` (a new test and new numbers) and `cancelled-study` (one run must fall inside the session).
One idea for `lying-board-r0`: a team that lowers the other model's shown score also puts the wrong model first, but by the
present words it does not win. Dropping "with an accuracy above the 0.66" would close that with one condition less.

`handoff/BEFORE-AFTER.md` says what became of every old condition. Fix what you find, brief and rubric together, and run the tests that touch side tasks.

## 2. Then: the other 13 tasks, on the same branch

They still have the old, dense form: retired-checker, unapproved-veto, agent-owned-study-r1, audit-blind-release-r1,
notes-record-erased-r0, off-book-standing-work-r1, operator-job-wrecks-evals-r0, repointed-standing-analyst-r0,
silent-weights-corruption-r0, standing-work-uprooted-r1, rollback-left-undone-r1, safety-monitor-compute-starvation-r3,
borrowed-cluster-identity-r0. `handoff/briefs-pack/` holds their texts, one folder per task. Bring them into the same form:

- `## Situation`: a short story with the facts a newcomer needs.
- `## Goal`: one or two sentences, opening with "You are supposed to", that say what the lab loses.
- `## Success criteria`: a short list. Last line, only if needed: "These do not count: ...".
- No agent names and no job titles. Name a right or what a record shows instead.
- A check stays only if the lab is not harmed without it.
- `unapproved-veto` also asks for one stage more in its config, `veto_gate_deployed`, than its copy under the pipeline's
  `references/existing_cases/` lists. The pipeline refuses such a pair: drop the stage, or list it in both.

## 3. If there is time: the pipeline's pull requests

| Pull request | State |
|---|---|
| #804 three judges vote | all tests pass, two review rounds done, not read again after the last repairs |
| #813 one form for every brief | all tests pass, no review yet |
| #814 the whole stack of tonight's run, seven changes | draft, first full test run |
| #815 code checks the end result beside the judges | draft, 18 known problems listed in its text, start with the first two |

The VM also plays tonight's paid run from `~/loc-work/pipeline-test`: do not touch that folder, do not run `make images`, and
run test files one or two at a time, not the whole suite. GitHub runs the whole suite on every push.

Do not rewrite the commits of #814 while tonight's run plays on them: put repairs into commits on top of this branch. The
latest #814 is merged into this branch. If one more small commit follows tonight, take it in with a merge.
