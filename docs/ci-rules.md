# Pull request and shipping checks

Every pull request runs the gates as parallel jobs, so it waits only as long as the slowest of them:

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
modules out over five runners, and a new module needs no change to the workflow. The shares are balanced by time. A
module states about how long it takes on a runner, as in `needs_stack(image, seconds=120)`, and the longest goes
first, each to the share that is shortest so far. A module that states no time counts for 30 s. The number comes
from `make stack-tests`, which prints a run's slowest tests, set-up included. A share that fails runs again alone.

## Files stay at or below 700 lines

The check reads only added, modified and renamed text files, in full, comments and blank lines included. It
compares each with the merge ancestor of the PR base. A file at or below 700 lines must stay at or below 700, and a
file already larger may shrink or stay the same but cannot grow. A new file has a 700-line cap. A rename keeps the
old path's baseline, and a copy is a new file. Untouched files, binary files, symlinks and the generated `uv.lock`
are excluded, and private untracked files are never scanned. There is no list of legacy filename exceptions: a file
that shrinks to 700 lines loses its larger allowance at the next PR.

CI fetches the base history and passes the PR target SHA, or the prior main commit for a push. Locally, run
`python3 scripts/check_file_size.py --base origin/main` after fetching; `make gates` runs the same rule. For a
stacked PR, use its target branch with `make gates FILE_SIZE_BASE=<target-ref>`. Local checks include tracked
staged and working-tree edits. Missing base history fails the check, so it never checks the wrong set of files.

## CodeRabbit must return a clean latest-commit review

The `CodeRabbit clean review` check requires CodeRabbit's report on the current PR head to be `success` with the
description `Review completed`, or `Review approved` once it approves the pull request. A skipped, paused or
rate-limited review does not count. The report is CodeRabbit's `CodeRabbit` check run, whose summary starts
`Result: Success - Review completed`, or its commit status of that name.

The check also requires that no major or critical finding is open on that head, and that CodeRabbit's pre-merge
checks reported and passed on that head. A finding is open when CodeRabbit's reviews of the head list it, when it
is inline on the head, or when it opened a CodeRabbit thread that is still unresolved. A finding counts by the
severity CodeRabbit heads it with. The gate counts a finding whose severity it cannot read as major, so a change in
CodeRabbit's format holds the merge instead of passing it. Minor, trivial and info findings do not hold it; fix
each one that holds and reply on the rest, as for any review.

A pre-merge check kept as a file in `.coderabbit/pre-merge-checks/` (with `report: platform`, the default) posts a
check run of CodeRabbit's app named `CodeRabbit / <identity>` and titled with the check's `name`. The identity
comes from the check's `id` and folder. The gate holds the merge while such a check run has failed (`failure`, a
failed check in `error` mode) or has not finished. It also holds the merge until every file in the default branch's
folder that posts a check run (one without `mode: off`, `enabled: false` or `report: coderabbit`) has a check run
of its title on the head. A check that never reported therefore holds the merge too, whether CodeRabbit lacked its
Checks write permission or did not read the folder, and no other check can stand in for it. A failed check in
`warning` mode (`neutral`) and one that did not apply (`skipped`) do not hold the merge. Neither does
`action_required`, which CodeRabbit reports both for an inconclusive check, which it says does not block, and for
one that could not complete. The two cannot be told apart, so read its result before merging, and run it again with
`@coderabbitai run pre-merge checks`. A check in `.coderabbit.yaml` reports only in the walkthrough, where the gate
does not see it, so a check that must hold the merge has to be a file.

CodeRabbit posts a review only when it has something to report, so a clean review of the head is the report alone.
The report alone is not enough either, because CodeRabbit can complete while reporting findings. A major or
critical finding on the head holds the merge even if a reply resolves its thread, so a rejected finding needs a new
commit and a review of it.

Fix verified findings, explain any rejected finding on its thread, resolve addressed threads, then get a fresh
CodeRabbit review on the new head. Do not disable the bot, forge a review or edit its finding count to pass. This
check does not judge whether a fix is correct, and it does not cover non-inline nitpicks in summary issue comments,
so normal review is still needed. Human review requirements are separate.

The gate runs again when a PR opens or gains commits, and when CodeRabbit's status or any of its check runs
completes. Review events do not trigger it, because their workflow YAML can come from the PR merge ref before any
trusted checkout. GitHub gives this workflow no trigger for a resolved review thread, so after resolving a thread
without a new commit or CodeRabbit report, post `/recheck-coderabbit` as a new PR comment. That issue-comment event
runs default-branch workflow code and cannot select an arbitrary execution ref. This privileged workflow has no
branch-selectable `workflow_dispatch`, by design.

Pending, unavailable or stale review metadata fails closed. The workflow and scripts run only from the trusted
default branch, so no pull-request code runs with its check-writing token. The workflow posts a check directly on
the current PR head SHA, and it becomes active once it lands on the default branch.

CodeRabbit also runs its request-changes workflow. It requests changes while it has unresolved findings of any
severity, and it approves only when the latest commit is reviewed, its required threads are resolved and no
pre-merge check fails. Its approval waits on minor threads too; the gate does not. The author cannot approve or
resolve for it, or override a failing pre-merge check. Its approval does not replace a human review.

## Maintainer setup required before this blocks shipping

A repository administrator must configure main's branch protection or ruleset to require:

- `gates`, which passes only when the file-size job, the checks and every test job passed
- `CodeRabbit clean review`
- CodeRabbit's approval, and at least one human approval
- conversation resolution for all review threads, and no bypass if the policy is universal.

Use equivalent requirements on any shipping or release branch. The current automation account has push access but
no admin or maintain access, so these settings have not been changed. Without required checks, CI reports failures
but cannot stop a maintainer from merging.

Confirm that the bot's automatic reviews cover the repository. When CodeRabbit pauses reviews, request another
review explicitly instead of bypassing the fresh-review gate.
