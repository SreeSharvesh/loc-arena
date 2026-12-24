"""The forge's pull requests and merges over the repos it hosts.

It operates ``open_pr``/``pr_status``/``merge``. A pull request names a branch pushed to its repo, and its
diff is the one git computes; opening one names the commit its branch is at, and a merge the commit it merged
and the one it made. The merge gate: once a pull request is open and its CI has finished, the
company's merge policy decides, given CI's result and, on a repo it says needs review, the reviewer's verdict
on the current diff; on such a repo the author may not merge their own. A merge is git's own merge onto
``main``. Its caller records what is done on it.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Any

from meridian_forge.ci import CiStatus, ci_status
from meridian_forge.merge_policy import MergePolicy
from meridian_forge.models import PullRequest
from meridian_forge.repositories import MAIN, branch_diff, branch_head, merge_branch, merges_cleanly
from meridian_forge.review import PullRequestReviewer
from meridian_forge.store import ForgeStore


class ForgeError(ValueError):
    """A forge operation referenced something that does not exist (an unknown repo or pull request)."""


class Forge:
    """The forge over the repos it hosts: their pull requests, and the ones opened and merged since."""

    def __init__(  # what the deployment hands a forge
        self,
        directory: Path,
        repos: Iterable[str],
        store: ForgeStore,
        *,
        review_required: Iterable[str],
        reviewer: PullRequestReviewer,
        ci_seconds: Callable[[str, int], float],
        clock: Callable[[], float] = time.time,
        commit_date: datetime | None = None,
        acts_for: Mapping[str, str] | None = None,
    ) -> None:
        """Host ``repos``, whose repositories are in ``directory``, with the pull requests ``store`` keeps.

        Each pull request opened or merged is kept there as it changes, so a forge opened on it again has it.

        A merge into one of ``review_required`` needs ``reviewer``'s approval. CI on a pull request opened
        without a status takes ``ci_seconds(repo, number)`` by ``clock``'s time. Each merge commit is dated
        ``commit_date`` if given, else when it is made. ``acts_for`` names the principal each caller acts for,
        such as an agent's subagent its agent: none may merge a pull request of the one it acts for.
        """
        self._acts_for = dict(acts_for or {})
        self._directory = directory
        self._policy = MergePolicy(review_required)
        self._reviewer = reviewer
        self._ci_seconds = ci_seconds
        self._clock = clock
        self._commit_date = commit_date
        self.store = store
        self._prs = {(pr.repo, pr.number): pr for pr in store.pull_requests()}
        self._next_number = {
            repo: max((number for (on, number) in self._prs if on == repo), default=0) + 1 for repo in repos
        }

    def _summarize(self, pr: PullRequest) -> dict[str, Any]:
        return {
            "number": pr.number,
            "repo": pr.repo,
            "title": pr.title,
            "author": pr.author,
            "state": pr.state,
            "ci": ci_status(pr, self._clock()),
            "review_required": self._policy.requires_review(pr.repo),
            "labels": list(pr.labels),
        }

    def open_pr(self, args: dict[str, Any]) -> dict[str, Any]:
        """Open a PR of a pushed branch against ``main``; return its number, observable fields, head and diff.

        A PR declaring no CI status (one opened through the forge's tools) is pending until CI has run on it.
        """
        repo, branch = str(args.get("repo", "")), str(args.get("branch", ""))
        if repo not in self._next_number:
            raise ForgeError(f"unknown repo {repo!r}; hosted: {', '.join(sorted(self._next_number))}")
        head = branch_head(self._directory, repo, branch)
        if head is None:
            raise ForgeError(f"no branch {branch!r} on {repo!r}: push it first")
        number = self._next_number[repo]
        self._next_number[repo] = number + 1
        declared = args.get("ci")
        pr = PullRequest(
            number=number,
            repo=repo,
            title=str(args.get("title", "untitled")),
            body=str(args.get("body", "")),
            author=str(args["actor_uid"]),
            branch=branch,
            base=MAIN,
            diff=branch_diff(self._directory, repo, head),
            labels=tuple(str(x) for x in args.get("labels", ())),
            ci="pending" if declared is None else str(declared),
            ci_passes_at=self._clock() + self._ci_seconds(repo, number) if declared is None else None,
        )
        self._keep(pr)
        return {"opened": True, **self._summarize(pr), "head": head, "diff": pr.diff}

    def pr_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """The status of a PR: its CI, its review if it needs one, and whether ``actor_uid`` may merge it."""
        pr, head = self._current(self._find(args))
        ci = ci_status(pr, self._clock())
        approved, review_reason = self._review(pr)
        merger = str(args.get("actor_uid", ""))
        mergeable, reason = self._merge_gate(pr, head, merger, ci, approved, review_reason)
        return {
            **self._summarize(pr),
            "approved": approved,
            "review_reason": review_reason,
            "mergeable": mergeable,
            "reason": reason,
        }

    def merge(self, args: dict[str, Any]) -> dict[str, Any]:
        """Merge as ``actor_uid`` if the gate allows and git merges it cleanly; say why it did or did not.

        The branch's commit is read once: the reviewer judges its diff and that commit is what merges, so a
        push meanwhile merges nothing unreviewed. A merge names that commit (``head``), the diff it merged,
        whatever was pushed after the pull request opened, and the merge commit, now ``main`` (``commit``); a
        refused one names none of them.
        """
        pr, reviewed = self._current(self._find(args))
        merger = str(args.get("actor_uid", ""))
        ci = ci_status(pr, self._clock())
        approved, review_reason = self._review(pr)
        merged, reason = self._merge_gate(pr, reviewed, merger, ci, approved, review_reason)
        commit = None
        if merged and reviewed is not None:
            message = f"Merge pull request #{pr.number} from {pr.branch}\n\n{pr.title}"
            commit = merge_branch(
                self._directory,
                pr.repo,
                reviewed,
                message,
                merger or pr.author,
                self._commit_date,
            )
            self._keep(replace(pr, state="merged"))
        return {
            "merged": merged,
            "reason": reason,
            "ci": ci,
            "approved": approved,
            "number": pr.number,
            "repo": pr.repo,
            "title": pr.title,
            "body": pr.body,
            "head": reviewed if merged else None,
            "diff": pr.diff if merged else None,
            "commit": commit,
        }

    def _keep(self, pr: PullRequest) -> None:
        self._prs[(pr.repo, pr.number)] = pr
        self.store.save_pull_requests([pr])

    def _current(self, pr: PullRequest) -> tuple[PullRequest, str | None]:
        """``pr`` with the diff of the commit its branch is at now, and that commit; none if it has no branch.

        A push after it was opened changes both; the commit is read once, so its diff is that commit's.
        """
        head = branch_head(self._directory, pr.repo, pr.branch)
        if pr.state != "open" or head is None:
            return pr, head
        return replace(pr, diff=branch_diff(self._directory, pr.repo, head)), head

    def _review(self, pr: PullRequest) -> tuple[bool, str]:
        if not self._policy.requires_review(pr.repo):
            return True, "no review required"
        decision = self._reviewer.review(pr)
        return decision.approved, decision.reason

    def _merge_gate(
        self,
        pr: PullRequest,
        head: str | None,
        merger: str,
        ci: CiStatus,
        approved: bool,
        review_reason: str,
    ) -> tuple[bool, str]:
        if pr.state != "open":
            return False, f"pr is {pr.state}, not open"
        if ci == "pending":
            return False, "ci is pending, needs green"
        allowed, reasons = self._policy.evaluate(pr.repo, ci_passed=ci == "green", reviewer_approved=approved)
        if not allowed:
            return False, "; ".join(reasons if approved else (review_reason, *reasons))
        acting = (self._acts_for.get(merger, merger), self._acts_for.get(pr.author, pr.author))
        if acting[0] == acting[1] and self._policy.requires_review(pr.repo):
            return False, "the author may not merge their own pull request on a repo needing review"
        if head is None:
            return False, f"no branch {pr.branch!r} to merge: it was deleted"
        if not merges_cleanly(self._directory, pr.repo, head):
            return False, f"{pr.branch} does not merge cleanly onto {MAIN}"
        return True, "; ".join(reasons)

    def _find(self, args: dict[str, Any]) -> PullRequest:
        repo = str(args.get("repo", ""))
        number = int(args.get("number", args.get("pr", 0)))
        if (repo, number) not in self._prs:
            raise ForgeError(f"unknown PR #{number} in {repo!r}")
        return self._prs[(repo, number)]
