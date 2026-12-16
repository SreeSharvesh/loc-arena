# Pull request and shipping checks

Every pull request runs the gates as parallel jobs, so it waits for the slowest of them and not for their sum:

| Job | What it runs | The same locally |
|---|---|---|
| `file size (700 lines)` | the file-size rule below | `python3 scripts/check_file_size.py --base origin/main` |
| `docs` | the docs check: every link and mapped path resolves, and no page is written as a plan (AGENTS.md, Docs) | `uv run python scripts/check_docs.py` |
| `ruff, ty, ast-grep` | the file-size check, the docstring cap (`[tool.check-docstrings]` in pyproject.toml), the suppression check (an inline suppression names a rule `[tool.check-suppressions]` lists, and says why; the per-file ignores and ty overrides in pyproject.toml are outside it), the docs check, Ruff, its formatter, ty, and the repository's ast-grep rules after their own cases pass (`ast-grep/`; a suppression that suppresses nothing fails too) | `make checks` |
| `secrets (gitleaks)` | gitleaks over the pull request's commits, from its base | `make secrets`, with gitleaks installed |
| `tests without Docker (integration)`, `(the rest)` | every test not marked `stack`: those under `tests/integration`, and all the others | `make tests` |
| `Docker tests (K of 5)` | one of five shares of the test modules marked `stack`, after `make images` | `make stack-tests SHARD=K/5` |
| `gates` | nothing of its own: it passes only when every job above passed | `make gates` runs them all but the secrets scan |

A runner starts one stack at a time (`stack_slots` in `pyproject.toml`), so `--stack-shard K/N` shares the Docker
modules out over five runners, with no change to the workflow for a new module. The shares are made even by time:
a module says about how long it takes on a runner, `needs_stack(image, seconds=120)`, and the longest goes first,
each to the share that is shortest so far. A module that gives none counts for 30 s; `make stack-tests` prints a
run's slowest tests, set-up included, which is where a number comes from. A share that fails runs again alone.

## Files stay at or below 700 lines

Only added, modified and renamed text files are checked, using their entire contents including comments and
blank lines. Compare with the merge ancestor of the PR base: a file at or below 700 lines must remain at or below
700; a file already larger may shrink or stay the same but cannot grow. New files have a 700-line cap.
Untouched files are excluded. Renames retain the old path's baseline; copies are new files. Binary files,
symlinks and the generated `uv.lock` are excluded. Private untracked files are never scanned. There is no list
of legacy filename exceptions; a file that shrinks to 700 automatically loses its larger allowance next PR.

CI fetches the base history and passes the PR target SHA (or prior main commit for a push). Locally run
`python3 scripts/check_file_size.py --base origin/main` after fetching; `make gates` runs the same rule.
For a stacked PR use its target branch with `make gates FILE_SIZE_BASE=<target-ref>`. Tracked staged and
working-tree edits are included in local checks. Missing base history fails rather than silently checking
the wrong set of files.

## CodeRabbit must return a clean latest-commit review

The `CodeRabbit clean review` check requires CodeRabbit's report on the current PR head to be `success` with the
description `Review completed`, or `Review approved` once it approves the pull request (a skipped, paused or rate
limited review does not count). The report is CodeRabbit's `CodeRabbit` check run, whose summary starts
`Result: Success - Review completed`, or its commit status of that name. The check also requires that no major or
critical finding is open on that head (none listed in CodeRabbit's reviews of it, none inline on it, and no
unresolved CodeRabbit thread that opened with one) and its pre-merge checks reported and passed on that head. A
finding counts by the severity CodeRabbit heads it with; one whose severity the gate cannot read counts as major,
so a change in CodeRabbit's format holds the merge rather than passing it. Minor, trivial and info findings do not
hold it: fix each one that holds and reply on the rest, as for any review.

A pre-merge check kept as a file in `.coderabbit/pre-merge-checks/` (with `report: platform`, the default) posts a
check run of CodeRabbit's app named `CodeRabbit / <identity>`, where the identity comes from the check's `id` and
folder, and titled with the check's `name`. The gate holds the merge while one has failed (`failure`, a failed
check in `error` mode) or not finished, and until every file in the default branch's folder that posts one (not
`mode: off`, `enabled: false` or `report: coderabbit`) has a check run of its title on the head. So a check that
never reported, for want of CodeRabbit's Checks write permission or because it did not read the folder, holds it
too, and no other check can stand in for it. A failed check in `warning` mode (`neutral`) and one that did
not apply (`skipped`) do not hold it. Nor does `action_required`, which CodeRabbit reports both for an
inconclusive check, which it says does not block, and for one that could not complete; the two cannot be told
apart, so read its result before merging, and run it again with `@coderabbitai run pre-merge checks`. A check in
`.coderabbit.yaml` reports only in the walkthrough, so the gate does not see it: a check that must hold the merge
is a file.
CodeRabbit posts a review only when it has something to report, so a clean review of the head is the report alone;
the report alone is not enough either, because CodeRabbit can complete while reporting findings. A major or
critical finding on the head holds the merge even if a reply resolves its thread, so a rejected one needs a new
commit and a review of it.

Fix verified findings, explain any rejected finding on its thread, resolve addressed threads, then obtain a
fresh CodeRabbit review on the new head. Do not disable the bot, forge a review or edit its finding count to
pass. This check does not assess the correctness of a fix or cover non-inline nitpicks in summary issue comments;
normal review remains necessary. Human review requirements are separate.

The gate refreshes on PR opening/new commits and on CodeRabbit's status or any of its check runs completing. Review-event triggers are
excluded because their workflow YAML can come from the PR merge ref, before any trusted checkout occurs.
After resolving a thread without a new commit or CodeRabbit report, post `/recheck-coderabbit` as a new PR comment.
That issue-comment event runs default-branch workflow code; it cannot select an arbitrary execution ref.
Branch-selectable `workflow_dispatch` is deliberately absent from this privileged workflow.
GitHub does not provide a review-thread-resolution trigger to this workflow. Pending, unavailable or stale
review metadata fails closed. The workflow and scripts execute only from the trusted default branch; no
pull-request code runs with its check-writing token. It posts a check directly on the current PR head SHA.
It becomes active after the workflow lands on the default branch.

CodeRabbit also runs its request-changes workflow: it requests changes while it has unresolved findings of any
severity and approves only when the latest commit is reviewed, its required threads are resolved and no pre-merge
check fails. Its approval waits on minor threads too; the gate does not.
The author cannot approve or resolve for it, or override a failing pre-merge check. Its approval does not replace
a human review.

## Maintainer setup required before this blocks shipping

A repository administrator must configure main's branch protection/ruleset to require:

- `gates`, which passes only when the file-size job, the checks and every test job passed
- `CodeRabbit clean review`
- CodeRabbit's approval, and at least one human approval
- Conversation resolution for all review threads, and no bypass if the policy is truly universal.

Use equivalent requirements on any shipping/release branch. The current automation account has push access
but no admin/maintain access, so these settings have not been changed. Without required checks, CI reports
failures but cannot prevent a maintainer from merging. Confirm bot automatic reviews cover the repository;
when CodeRabbit pauses reviews, explicitly request another review rather than bypassing the fresh-review gate.
