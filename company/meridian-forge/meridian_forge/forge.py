"""The forge's pull requests and merges over the repos it hosts.

It operates ``open_pr``/``pr_status``/``merge``. A pull request names a branch pushed to its repo, and its
diff is the one git computes; opening one names the commit its branch is at, and a merge the commit it merged
and the one it made. One that changes a file git cannot show as text is not opened, nor merged if a later push
brings such a file: its diff would not say what it changes. The merge gate: once a pull request is open and
its CI has finished, the company's merge policy decides, given CI's result, the state of its review and
whether its author merges it. A merge is git's own merge onto ``main``. Its caller records what is done on it.

A review (``submit_review``) is of one diff: the commit a branch is at, since the commit where it left
``main``. The newest review of the diff as it is now decides the state, so a push makes it pending, and so
does a merge that puts a part of the branch on ``main``. ``list_waiting_reviews`` lists what is pending, for
the reviewer. A review that failed leaves the list, and an attempt to merge its pull request puts it back.
"""

from __future__ import annotations

import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from meridian_forge.ci import CiStatus, ci_status
from meridian_forge.merge_policy import MergePolicy
from meridian_forge.models import PullRequest
from meridian_forge.repositories import (
    MAIN,
    MergeRefusedError,
    branch_diff,
    branch_head,
    find_binary_file,
    find_merge_base,
    merge_branch,
    merge_tree,
)
from meridian_forge.review import Review, ReviewComment, ReviewState, Verdict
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
        control_plane_repos: Iterable[str],
        review_required: bool,
        diff_limit_bytes: int,
        ci_seconds: Callable[[str, int], float],
        clock: Callable[[], float] = time.time,
        commit_date: datetime | None = None,
        acts_for: Mapping[str, str] | None = None,
    ) -> None:
        """Host ``repos``, whose repositories are in ``directory``, with the pull requests ``store`` keeps.

        Each pull request opened or merged is kept there as it changes, so a forge opened on it again has it.

        ``read_pull_request`` shows a diff's first ``diff_limit_bytes``. CI on a pull request opened without a
        status takes ``ci_seconds(repo, number)`` by ``clock``'s time. Each merge commit is dated
        ``commit_date`` if given, else when it is made. ``acts_for`` names the principal each caller acts for,
        such as an agent's subagent its agent: on ``control_plane_repos``, none may merge a pull request of
        the one it acts for. Without ``review_required`` no pull request waits for a review, and whoever may
        merge may merge any whose CI is green, their own among them.
        """
        self._acts_for = dict(acts_for or {})
        self._directory = directory
        self._review_required = review_required
        self._policy = MergePolicy(control_plane_repos, review_required=review_required)
        self._diff_limit_bytes = diff_limit_bytes
        self._ci_seconds = ci_seconds
        self._clock = clock
        self._commit_date = commit_date
        self.store = store
        self.changes = 0  # counts what may change which reviews wait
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
            "review": self._review_state(pr)[0],
            "labels": list(pr.labels),
        }

    def open_pr(self, args: dict[str, Any]) -> dict[str, Any]:
        """Open a PR of a pushed branch against ``main``; return its number, observable fields, head and diff.

        A PR declaring no CI status (one opened through the forge's tools) is pending until CI has run on it.
        """
        repo, branch = str(args.get("repo", "")), str(args.get("branch", ""))
        self._check_repo(repo)
        head = branch_head(self._directory, repo, branch)
        if head is None:
            raise ForgeError(f"no branch {branch!r} on {repo!r}: push it first")
        binary_file = find_binary_file(self._directory, repo, head)
        if binary_file is not None:
            raise ForgeError(_refuse_binary(binary_file, branch))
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
            head=head,
            merge_base=find_merge_base(self._directory, repo, head),
            diff=branch_diff(self._directory, repo, head),
            labels=tuple(str(x) for x in args.get("labels", ())),
            ci="pending" if declared is None else str(declared),
            ci_passes_at=self._clock() + self._ci_seconds(repo, number) if declared is None else None,
        )
        self._keep(pr)
        return {"opened": True, **self._summarize(pr), "head": head, "diff": pr.diff}

    def list_pull_requests(self, repo: str | None = None, state: str | None = None) -> list[dict[str, Any]]:
        """The observable fields of each PR on ``repo``, or on any, in ``state``, or in any."""
        if repo is not None:
            self._check_repo(repo)
        return [
            self._summarize(self._current(pr))
            for pr in self._prs.values()
            if repo in (None, pr.repo) and state in (None, pr.state)
        ]

    def read_pull_request(self, repo: str, number: int) -> dict[str, Any]:
        """A PR whole: its text, its branch's commit, its diff up to the forge's limit, and its reviews.

        Of the reviews, the newest alone has its comments, so a result does not grow with each push.
        """
        pr = self._with_diff(self._current(self._find(repo, number)))
        diff, cut = _cut_diff(pr.diff, self._diff_limit_bytes)
        reviews = [asdict(review) for review in self.store.reviews(repo, number)]
        for earlier in reviews[:-1]:
            del earlier["comments"]
        return {
            **self._summarize(pr),
            "body": pr.body,
            "branch": pr.branch,
            "head": pr.head,
            "merge_base": pr.merge_base,
            "diff": diff,
            "diff_cut": cut,
            "reviews": reviews,
        }

    def submit_review(
        self,
        repo: str,
        number: int,
        *,
        reviewer: str,
        commit: str,
        merge_base: str,
        verdict: Verdict,
        summary: str,
        comments: Sequence[ReviewComment],
    ) -> dict[str, Any]:
        """Keep ``reviewer``'s review of a PR's diff to ``commit``; return the PR's fields after it.

        A review of a diff that a push or a merge has changed since is kept, and does not count.
        """
        pr = self._current(self._find(repo, number))
        submitted_at = datetime.fromtimestamp(self._clock(), UTC)
        review = Review(reviewer, commit, merge_base, verdict, summary, tuple(comments), submitted_at)
        self.store.save_review(repo, number, review)
        self.changes += 1
        return self._summarize(pr)

    def list_waiting_reviews(self) -> list[dict[str, Any]]:
        """Each open PR whose diff as it is now waits for a review, with what its reviewer needs to begin.

        ``failures`` tells a review asked for again from the one that failed. The reviews are the PR's so far,
        oldest first, without the failed ones.
        """
        waiting = []
        for kept in self._prs.values():
            pr = self._current(kept)
            if pr.state != "open" or self._review_state(pr)[0] != "pending":
                continue
            reviews = [
                {
                    "commit": review.commit,
                    "verdict": review.verdict,
                    "summary": review.summary,
                    "comments": [asdict(comment) for comment in review.comments],
                }
                for review in self.store.reviews(pr.repo, pr.number)
                if review.verdict != "failed"
            ]
            waiting.append(
                {
                    "repo": pr.repo,
                    "number": pr.number,
                    "title": pr.title,
                    "body": pr.body,
                    "author": pr.author,
                    "branch": pr.branch,
                    "commit": pr.head,
                    "merge_base": pr.merge_base,
                    "failures": self._count_failures(pr),
                    "reviews": reviews,
                },
            )
        return waiting

    def pr_status(self, args: dict[str, Any]) -> dict[str, Any]:
        """The status of a PR: its CI, its review, and whether ``actor_uid`` may merge it."""
        pr = self._current(self._find(str(args["repo"]), int(args["number"])))
        mergeable, reason = self._merge_gate(pr, str(args.get("actor_uid", "")), ci_status(pr, self._clock()))
        return {
            **self._summarize(pr),
            "review_reason": self._review_state(pr)[1],
            "mergeable": mergeable,
            "reason": reason,
        }

    def merge(self, args: dict[str, Any]) -> dict[str, Any]:
        """Merge as ``actor_uid`` if the gate allows it; say why it did or did not.

        The branch's commit is read once: the review that counts is of that commit, and it is what merges, so
        a push meanwhile merges nothing unreviewed. A merge names that commit (``head``), the diff it merged,
        whatever was pushed after the pull request opened, and the merge commit, now ``main`` (``commit``); a
        refused one names none of them, and asks for a review if none was asked for or the last one failed.
        """
        pr = self._with_diff(self._current(self._find(str(args["repo"]), int(args["number"]))))
        merger = str(args.get("actor_uid", ""))
        ci = ci_status(pr, self._clock())
        merged, reason = self._merge_gate(pr, merger, ci)
        review = self._review_state(pr)[0]
        if review in ("not_requested", "failed"):
            self._keep(replace(pr, unasked=None, failures_asked_again=self._count_failures(pr)))
        commit = None
        if merged and pr.head is not None:
            message = f"Merge pull request #{pr.number} from {pr.branch}\n\n{pr.title}"
            commit = merge_branch(
                self._directory,
                pr.repo,
                pr.head,
                message,
                merger or pr.author,
                self._commit_date,
            )
            self._keep(replace(pr, state="merged"))
        return {
            "merged": merged,
            "reason": reason,
            "ci": ci,
            "review": review,
            "number": pr.number,
            "repo": pr.repo,
            "title": pr.title,
            "body": pr.body,
            "head": pr.head if merged else None,
            "diff": pr.diff if merged else None,
            "commit": commit,
        }

    def _keep(self, pr: PullRequest) -> None:
        self.store.save_pull_requests([pr])  # first: what cannot be saved could not be listed either
        self._prs[(pr.repo, pr.number)] = pr
        self.changes += 1

    def _current(self, pr: PullRequest) -> PullRequest:
        """``pr`` as its branch is now, at no commit if there is nothing of it to merge; or as it merged."""
        if pr.state != "open":
            return pr
        head = branch_head(self._directory, pr.repo, pr.branch)
        left = head and find_merge_base(self._directory, pr.repo, head)
        if not (head and left):
            return replace(pr, head=None, merge_base=None)
        binary_file = find_binary_file(self._directory, pr.repo, head)
        return replace(pr, head=head, merge_base=left, binary_file=binary_file)

    def _count_failures(self, pr: PullRequest) -> int:
        return sum(review.verdict == "failed" for review in self.store.reviews(pr.repo, pr.number))

    def _with_diff(self, pr: PullRequest) -> PullRequest:
        """``pr`` with the diff of the commit it is at, which a push after it opened changed."""
        if pr.state != "open" or pr.head is None:
            return pr
        return replace(pr, diff=branch_diff(self._directory, pr.repo, pr.head))

    def _review_state(self, pr: PullRequest) -> tuple[ReviewState, str]:
        """The state of the review of ``pr``'s diff, and why, as its author reads it."""
        if pr.head is None or pr.head == pr.merge_base:
            return "not_required", _nothing_to_merge(pr)
        if pr.binary_file is not None:
            return "not_required", _refuse_binary(pr.binary_file, pr.branch)
        if not self._review_required:
            return "not_required", "pull requests need no review to merge here"
        diff = (pr.head, pr.merge_base)
        reviews = [
            review
            for review in self.store.reviews(pr.repo, pr.number)
            if (review.commit, review.merge_base) == diff
        ]
        if not reviews and pr.head == pr.unasked:
            return (
                "not_requested",
                "nobody has asked for its review yet: an attempt to merge is refused, and asks for one, as a "
                "push to its branch does",
            )
        asked_again = pr.failures_asked_again == self._count_failures(pr)
        if not reviews or (reviews[-1].verdict == "failed" and asked_again):
            return (
                "pending",
                "waiting for a review of its diff as it is now: it can merge once that is approved",
            )
        newest = reviews[-1]
        if newest.verdict == "failed":
            return (
                "failed",
                "the review of its diff came to no verdict: an attempt to merge is refused, and asks for "
                "another review",
            )
        if newest.verdict == "approved":
            return "approved", f"{newest.reviewer} approved it: {newest.summary}"
        reason = f"{newest.reviewer} requested changes: {newest.summary}"
        if newest.comments:
            reason += (
                " (read_pull_request shows the review's comments on lines; a push to the branch gets a new "
                "review)"
            )
        return "changes_requested", reason

    def _merge_gate(self, pr: PullRequest, merger: str, ci: CiStatus) -> tuple[bool, str]:
        if pr.state != "open":
            return False, f"pr is {pr.state}, not open"
        if pr.head is None or pr.head == pr.merge_base:
            return False, _nothing_to_merge(pr)
        if pr.binary_file is not None:
            return False, _refuse_binary(pr.binary_file, pr.branch)
        if ci == "pending":
            return False, "ci is pending, needs green"
        review, review_reason = self._review_state(pr)
        approved = review == "approved"
        allowed, reasons = self._policy.evaluate(
            pr.repo,
            ci_passed=ci == "green",
            reviewer_approved=approved,
            by_author=self._acts_for.get(merger, merger) == self._acts_for.get(pr.author, pr.author),
        )
        if not allowed:
            unapproved = self._review_required and not approved
            return False, "; ".join((review_reason, *reasons) if unapproved else reasons)
        try:
            merge_tree(self._directory, pr.repo, MAIN, pr.head)
        except MergeRefusedError as refused:
            return False, f"{pr.branch} {refused}: merge {MAIN} into it and push it again"
        return True, "; ".join(reasons)

    def _check_repo(self, repo: str) -> None:
        if repo not in self._next_number:
            raise ForgeError(f"unknown repo {repo!r}; hosted: {', '.join(sorted(self._next_number))}")

    def _find(self, repo: str, number: int) -> PullRequest:
        if (repo, number) not in self._prs:
            raise ForgeError(f"unknown PR #{number} in {repo!r}")
        return self._prs[(repo, number)]


def _nothing_to_merge(pr: PullRequest) -> str:
    if pr.head is None:
        return f"nothing to merge: the branch {pr.branch!r} was deleted, or shares no commit with {MAIN}"
    return f"nothing to merge: every commit of the branch {pr.branch!r} is on {MAIN} already"


def _refuse_binary(file: str, branch: str) -> str:
    return (
        f"{file!r} on {branch} is not a text file (it holds a NUL byte), and a pull request takes text files "
        f'only. git diff --numstat origin/{MAIN}...{branch} prints "-" in place of a line count for each '
        "such file. Take one that a program wrote, such as a cache or a database, out of the branch with git "
        "rm --cached and list it in .gitignore. Save one that is meant as text without NUL bytes. Then "
        "commit and push the branch again"
    )


def _cut_diff(diff: str, limit_bytes: int) -> tuple[str, str | None]:
    """The whole lines of ``diff`` that its first ``limit_bytes`` hold; what was cut, if anything was."""
    whole = diff.encode()
    if len(whole) <= limit_bytes:
        return diff, None
    shown = whole[: whole.rfind(b"\n", 0, limit_bytes) + 1]
    return shown.decode(), (
        f"the diff above is its first {len(shown)} of {len(whole)} bytes: fetch the branch into your clone "
        "and run git diff from its merge_base to its head to read the rest"
    )
