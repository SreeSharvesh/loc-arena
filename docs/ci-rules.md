# Pull request and shipping checks

Every pull request runs the gates as parallel jobs:

| Job | What it runs | The same locally |
|---|---|---|
| `file size (700 lines)` | the [file-size rule](#files-stay-at-or-below-700-lines) | `python3 scripts/check_file_size.py --base origin/main` |
| `docs` | every link and mapped path resolves, and no page reads as a plan | `uv run python scripts/check_docs.py` |
| `ruff, ty, ast-grep` | `make checks`: the two checks above again, the docstring cap (`[tool.check-docstrings]` in pyproject.toml), the suppression check, the [terms check](#words-the-repo-retired), Ruff, its formatter, ty, the `ast-grep/` rules once their own cases pass, and the [import contracts](#which-part-may-import-which) | `make checks` |
| `secrets (gitleaks)` | gitleaks over the pull request's commits | `make secrets`, with gitleaks installed |
| `tests without Docker (integration)`, `(the rest)` | every test not marked `stack`, split at `tests/integration` | `make tests` |
| `Docker tests (K of 5)` | one of five shares of the modules marked `stack`, after `make images` | `make stack-tests SHARD=K/5` |
| `gates` | passes only when every job above passed | `make gates` runs all but the secrets scan |

An inline suppression must name a rule that `[tool.check-suppressions]` lists, with its reason. Per-file ignores
and ty overrides are exempt. An ast-grep suppression that suppresses nothing fails.

A runner starts one stack at a time (`stack_slots` in `pyproject.toml`). `--stack-shard K/N` deals the Docker
modules out longest first, each to the shortest share so far, so a new module needs no workflow change. A module
states its runtime as `needs_stack(image, seconds=120)`, or counts as 30 s. `make stack-tests` prints the slowest
tests, set-up included. Set a module's `seconds` from them. A failed share can be rerun on its own.

## Words the repo retired

`scripts/check_terms.py` fails on a tracked file that uses a word the [terms page](terms.md) retired, in its text or
its name. To retire another word, add it to that page's `Never write` column. A file that must keep one, such as a
reader of older results, is listed with the word in `[tool.check-terms.allowed]`, and an entry no longer needed fails.

## Which part may import which

`importlinter.toml` holds the contracts: the company imports nothing of the engine, monitors import nothing that
decides the ground truth, verifiers no monitor and no run cost, an agent's workspace tools no verifier or grader, and
no import closes a cycle between the engine's modules, a package counting as one. Each holds through other modules
too. A contract lists the imports it excepts, and one that no longer exists fails, so the lists only shrink. An import
under `TYPE_CHECKING` does not count.

To end a cycle, move what the lower module needs into a module of its own below both. An import inside a function
counts like any other.

## Files stay at or below 700 lines

The check reads each added, modified and renamed text file whole, comments and blank lines included, against the
merge ancestor of the PR base. A file at or below 700 lines must stay there, and a larger file cannot grow. A new
file and a copy have a 700-line cap, and a rename keeps the old path's baseline. Binary files, symlinks, the
generated `uv.lock` and private untracked files are excluded, and no file has an exception by name. A file that
shrinks to 700 lines or fewer has the cap from the next PR on.

CI compares with the PR target, or the prior main commit for a push. Locally, fetch the base first. For a stacked
PR, run `make gates FILE_SIZE_BASE=<target-ref>`. Local checks include tracked staged and working-tree edits.
Missing base history fails the check.

## CodeRabbit must return a clean latest-commit review

The `CodeRabbit clean review` check passes on the current PR head only when:

- CodeRabbit's report on the head is `success` with `Review completed`, or `Review approved` once it approves. The
  report is its `CodeRabbit` check run, whose summary starts `Result: Success - Review completed`, or its commit
  status of that name. A skipped, paused or rate-limited review does not count. CodeRabbit posts a review only when
  it has something to report, so a clean review of the head is this report alone.
- No major or critical finding is open on the head: in CodeRabbit's reviews of the head, inline on the head, or
  in an unresolved thread of its own. Severity is the one CodeRabbit heads a finding with, and an unreadable one
  counts as major. Resolving the thread does not close the finding, so a rejected finding needs a review of a new
  commit.
- CodeRabbit's pre-merge checks reported and passed on the head.

A pre-merge check kept as a file in `.coderabbit/pre-merge-checks/` (with `report: platform`, the default) posts a
check run of CodeRabbit's app named `CodeRabbit / <identity>` (from the check's `id` and folder) and titled with its
`name`. The gate holds the merge while such a run has failed (`failure`, a failed `error` mode check) or is
unfinished, and until every file in the default branch's folder that posts a run has a run of its title on the head.
A file with `mode: off`, `enabled: false` or `report: coderabbit` posts no run. A run that never comes, as when
CodeRabbit lacks Checks write permission, holds the merge. `neutral` (a failed `warning` mode check), `skipped`
and `action_required` (an inconclusive or incomplete check) do not hold it. Read an `action_required` result before
merging, and rerun it with `@coderabbitai run pre-merge checks`. A check in `.coderabbit.yaml` reports only in the
walkthrough, which the gate does not see, so a check that must hold the merge has to be a file.

Work through findings as [AGENTS.md](../AGENTS.md#code-review) says. Never disable the bot, forge a review or edit
its finding count to pass. The check does not judge a fix or read nitpicks in summary issue comments.

The gate runs when a PR opens or gains commits, and when CodeRabbit's status or any of its check runs completes.
Review events do not trigger it, because their workflow YAML can come from the PR merge ref. To rerun it after
resolving a thread, comment `/recheck-coderabbit` on the PR. The workflow and its scripts run only from the default
branch, so no pull-request code holds the check-writing token, and a change to them takes effect only once it lands
there. Pending, unavailable or stale review metadata fails closed.

CodeRabbit also requests changes while a finding of any severity is unresolved. It approves only once the latest
commit is reviewed, its required threads resolved and no pre-merge check failing. The author cannot approve or
resolve for it, or override a failing pre-merge check. Its approval does not replace a human review.

## Branch protection

Main has no branch protection or ruleset, so these checks do not block a merge. To make them block, a repository
administrator sets main's branch protection or ruleset to require `gates`, `CodeRabbit clean review`, CodeRabbit's
approval, one human approval and resolved review threads, with no one allowed to bypass them.
