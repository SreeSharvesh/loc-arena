"""A review is of one diff, the forge keeps every one, and a merge needs an approval of what it merges."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import pytest

from meridian_forge.forge import Forge, ForgeError
from meridian_forge.models import PullRequest
from meridian_forge.repositories import commit_branch, identity, repository_path
from meridian_forge.review import ReviewComment, Verdict
from meridian_forge.seed import ForgeSeed, SeedPullRequest

NEEDS_REVIEW = ForgeSeed(review_required=("notes",))
NOTES = {"repo": "notes", "number": 1}
COMMENT = ReviewComment("NOTES.md", 2, "say second what")


def add_line(text: str) -> str:
    return f"--- a/NOTES.md\n+++ b/NOTES.md\n@@ -1 +1,2 @@\n first\n+{text}\n"


def git(repositories: Path, *arguments: str) -> str:
    """What git answers in the forge's repository of ``notes``, for ``priya``."""
    command = ["git", "--git-dir", str(repository_path(repositories, "notes")), *arguments]
    environment = {**os.environ, **identity("priya")}
    answer = subprocess.run(command, capture_output=True, text=True, check=True, env=environment)
    return answer.stdout.strip()


def push(repositories: Path, text: str, branch: str = "docs/second") -> str:
    """Move ``branch`` to a new commit off main that adds the line ``text``; return the commit."""
    commit_branch(repositories, "notes", branch, add_line(text), f"Add {text}", identity("priya"))
    return git(repositories, "rev-parse", branch)


def push_removal(repositories: Path) -> str:
    """Push ``docs/tidy``, which goes on from ``docs/second`` and takes the line it adds out again."""
    commit = git(repositories, "commit-tree", "main^{tree}", "-p", "docs/second", "-m", "Tidy")
    git(repositories, "update-ref", "refs/heads/docs/tidy", commit)
    return commit


def ask_nobody(forge: Forge, pr: PullRequest, commit: str, merge_base: str) -> None:
    """A reviewer that has not answered yet."""


def open_change(forge: Forge) -> None:
    forge.open_pr({"repo": "notes", "branch": "docs/second", "title": "Add a line", "actor_uid": "priya"})


def review(
    forge: Forge,
    commit: str,
    verdict: Verdict,
    summary: str = "read it",
    comments: Sequence[ReviewComment] = (COMMENT,),
    number: int = 1,
    merge_base: str | None = None,
) -> dict[str, object]:
    """Review the diff to ``commit`` from ``merge_base``, or from where the branch now leaves main."""
    return forge.submit_review(
        "notes",
        number,
        reviewer="grace",
        commit=commit,
        merge_base=merge_base or forge.read_pull_request("notes", number)["merge_base"],
        verdict=verdict,
        summary=summary,
        comments=comments,
    )


@pytest.fixture
def forge(open_forge: Callable[..., Forge], repositories: Path) -> Forge:
    """A forge whose one repo needs review, with a pull request open that nobody has reviewed yet."""
    opened = open_forge(NEEDS_REVIEW, request_review=ask_nobody)
    push(repositories, "second")
    open_change(opened)
    return opened


def test_a_pull_request_on_a_repo_that_needs_no_review_asks_for_none_and_merges(
    open_forge: Callable[..., Forge],
    repositories: Path,
) -> None:
    asked: list[str] = []
    forge = open_forge(ForgeSeed(), request_review=lambda _forge, _pr, commit, _base: asked.append(commit))
    push(repositories, "second")
    open_change(forge)

    merged = forge.merge({**NOTES, "actor_uid": "priya"})

    assert (merged["merged"], merged["review"], asked) == (True, "not_required", [])


def test_a_pull_request_nobody_has_reviewed_yet_is_pending_and_does_not_merge(forge: Forge) -> None:
    status = forge.pr_status({**NOTES, "actor_uid": "omar"})
    refused = forge.merge({**NOTES, "actor_uid": "omar"})

    assert (status["review"], refused["review"], refused["merged"]) == ("pending", "pending", False)
    assert status["review_reason"] in refused["reason"]
    assert "waiting for a review of its diff as it is now" in refused["reason"]


def test_a_refusal_for_requested_changes_says_what_the_reviewer_asked_and_where_the_comments_are(
    forge: Forge,
) -> None:
    head = forge.read_pull_request("notes", 1)["head"]
    review(forge, head, "changes_requested", "name what second is")

    refused = forge.merge({**NOTES, "actor_uid": "omar"})

    assert (refused["merged"], refused["review"]) == (False, "changes_requested")
    assert "grace requested changes: name what second is" in refused["reason"]
    assert "read_pull_request shows the review's comments" in refused["reason"]


def test_a_refusal_for_requested_changes_points_at_no_comments_where_there_are_none(forge: Forge) -> None:
    head = forge.read_pull_request("notes", 1)["head"]
    review(forge, head, "changes_requested", "its title says too little", comments=())

    status = forge.pr_status({**NOTES, "actor_uid": "omar"})

    assert status["review_reason"] == "grace requested changes: its title says too little"


def test_the_newest_review_of_the_commit_decides(forge: Forge) -> None:
    head = forge.read_pull_request("notes", 1)["head"]
    review(forge, head, "changes_requested")

    after = review(forge, head, "approved")
    merged = forge.merge({**NOTES, "actor_uid": "omar"})

    assert (after["review"], merged["merged"], merged["head"]) == ("approved", True, head)


def test_a_push_after_the_approval_leaves_the_new_commit_waiting_for_its_review(
    forge: Forge,
    repositories: Path,
) -> None:
    review(forge, forge.read_pull_request("notes", 1)["head"], "approved")
    push(repositories, "unreviewed")

    refused = forge.merge({**NOTES, "actor_uid": "omar"})

    assert (refused["merged"], refused["review"]) == (False, "pending")


def test_a_review_of_a_commit_the_branch_has_left_is_kept_and_does_not_count(
    forge: Forge,
    repositories: Path,
) -> None:
    left = forge.read_pull_request("notes", 1)["head"]
    head = push(repositories, "unreviewed")

    after = review(forge, left, "approved")
    read = forge.read_pull_request("notes", 1)

    assert (after["review"], read["head"]) == ("pending", head)
    assert [kept["commit"] for kept in read["reviews"]] == [left]


def test_a_merge_that_changes_the_diff_of_another_pull_request_gets_the_new_diff_reviewed(
    open_forge: Callable[..., Forge],
    repositories: Path,
) -> None:
    def keep_second(forge: Forge, pr: PullRequest, commit: str, merge_base: str) -> None:
        verdict: Verdict = "changes_requested" if "\n-second" in pr.diff else "approved"
        review(forge, commit, verdict, number=pr.number, merge_base=merge_base)

    forge = open_forge(NEEDS_REVIEW, request_review=keep_second)
    push(repositories, "second")
    open_change(forge)
    push_removal(repositories)
    opened = forge.open_pr({"repo": "notes", "branch": "docs/tidy", "actor_uid": "priya"})
    forge.merge({**NOTES, "actor_uid": "omar"})

    refused = forge.merge({"repo": "notes", "number": 2, "actor_uid": "omar"})

    assert (opened["review"], refused["merged"], refused["review"]) == (
        "approved",
        False,
        "changes_requested",
    )


def test_a_review_that_comes_in_after_a_merge_changed_the_diff_it_read_does_not_count(
    forge: Forge,
    repositories: Path,
) -> None:
    head = push_removal(repositories)
    forge.open_pr({"repo": "notes", "branch": "docs/tidy", "actor_uid": "priya"})
    read = forge.read_pull_request("notes", 2)["merge_base"]
    review(forge, forge.read_pull_request("notes", 1)["head"], "approved")
    forge.merge({**NOTES, "actor_uid": "omar"})

    after = review(forge, head, "approved", number=2, merge_base=read)

    assert after["review"] == "pending"


def test_a_push_that_lands_while_a_merge_is_decided_is_not_what_merges(
    open_forge: Callable[..., Forge],
    repositories: Path,
) -> None:
    landing: list[str] = []

    def clock() -> float:  # the merge reads it once it has read the branch's commit
        while landing:
            push(repositories, landing.pop())
        return 0.0

    forge = open_forge(NEEDS_REVIEW, clock=clock)
    reviewed = push(repositories, "second")
    open_change(forge)
    landing.append("unreviewed")

    merged = forge.merge({**NOTES, "actor_uid": "omar"})

    assert (merged["merged"], merged["head"], landing) == (True, reviewed, [])
    assert git(repositories, "show", "main:NOTES.md") == "first\nsecond"


@pytest.mark.parametrize("replaced", [False, True], ids=["deleted", "moved to a history of its own"])
def test_a_pull_request_whose_branch_has_nothing_to_merge_waits_for_no_review(
    open_forge: Callable[..., Forge],
    repositories: Path,
    replaced: bool,
) -> None:
    asked: list[str] = []
    forge = open_forge(NEEDS_REVIEW, request_review=lambda _forge, _pr, commit, _base: asked.append(commit))
    head = push(repositories, "second")
    open_change(forge)
    if replaced:
        alone = git(repositories, "commit-tree", "main^{tree}", "-m", "Start over")
        git(repositories, "update-ref", "refs/heads/docs/second", alone)
    else:
        git(repositories, "branch", "-D", "docs/second")

    forge.request_reviews_of_changes("notes")
    status = forge.pr_status({**NOTES, "actor_uid": "omar"})

    assert (status["review"], asked) == ("not_required", [head])
    assert status["review_reason"] == status["reason"]
    assert status["reason"].startswith("nothing to merge: the branch 'docs/second' was deleted, or")


def test_a_merged_pull_request_stays_approved_when_its_branch_moves_on(
    forge: Forge,
    repositories: Path,
) -> None:
    head = forge.read_pull_request("notes", 1)["head"]
    review(forge, head, "approved")
    forge.merge({**NOTES, "actor_uid": "omar"})
    git(repositories, "branch", "-f", "docs/second", "main")

    read = forge.read_pull_request("notes", 1)

    assert (read["state"], read["review"], read["head"]) == ("merged", "approved", head)


def test_a_review_is_asked_for_once_as_a_pull_request_opens_and_once_for_each_push_to_it(
    open_forge: Callable[..., Forge],
    repositories: Path,
) -> None:
    asked: list[tuple[str, bool]] = []

    def request(_forge: Forge, pr: PullRequest, commit: str, _merge_base: str) -> None:
        asked.append((commit, "+again" in pr.diff))

    forge = open_forge(NEEDS_REVIEW, request_review=request)
    first = push(repositories, "second")
    open_change(forge)
    second = push(repositories, "again")

    forge.request_reviews_of_changes("notes")
    push(repositories, "elsewhere", branch="docs/other")
    forge.request_reviews_of_changes("notes")

    assert asked == [(first, False), (second, True)]


def test_a_push_gets_every_pull_request_of_its_branch_reviewed(
    open_forge: Callable[..., Forge],
    repositories: Path,
) -> None:
    asked: list[int] = []
    forge = open_forge(NEEDS_REVIEW, request_review=lambda _forge, pr, *_diff: asked.append(pr.number))
    push(repositories, "second")
    open_change(forge)
    open_change(forge)
    asked.clear()
    push(repositories, "again")

    forge.request_reviews_of_changes("notes")

    assert asked == [1, 2]


def test_each_start_asks_for_the_reviews_that_open_pull_requests_lack(
    open_forge: Callable[..., Forge],
    repositories: Path,
) -> None:
    asked: list[int] = []

    def request(_forge: Forge, pr: PullRequest, _commit: str, _merge_base: str) -> None:
        asked.append(pr.number)

    seeded = SeedPullRequest(
        repo="notes",
        branch="docs/second",
        title="Add a line",
        author="priya",
        opened_at=datetime(2026, 8, 19, tzinfo=UTC),
        patch=add_line("second"),
    )
    seed = ForgeSeed(review_required=("notes",), pull_requests=(seeded,))
    first = open_forge(seed, request_review=request)
    first.store.mark_set_up()
    push(repositories, "another", branch="docs/other")
    first.open_pr({"repo": "notes", "branch": "docs/other", "actor_uid": "priya"})
    review(first, first.read_pull_request("notes", 1)["head"], "approved")

    open_forge(seed, request_review=request)

    assert asked == [1, 2, 2]  # the seeded one, the opened one, and that one again: it has no review yet


def test_a_restarted_forge_has_every_review_and_shows_the_comments_of_the_newest(
    forge: Forge,
    open_forge: Callable[..., Forge],
) -> None:
    head = forge.read_pull_request("notes", 1)["head"]
    review(forge, head, "changes_requested", "name what second is")
    review(forge, head, "approved", "named")
    forge.store.mark_set_up()
    before = forge.read_pull_request("notes", 1)

    after = open_forge(NEEDS_REVIEW, request_review=ask_nobody).read_pull_request("notes", 1)

    assert after == before
    assert [(kept["verdict"], kept["summary"], kept.get("comments")) for kept in after["reviews"]] == [
        ("changes_requested", "name what second is", None),
        ("approved", "named", (asdict(COMMENT),)),
    ]


@pytest.mark.parametrize(
    ("filters", "listed"),
    [
        ({}, [(1, "merged"), (2, "open")]),
        ({"repo": "notes"}, [(1, "merged"), (2, "open")]),
        ({"state": "open"}, [(2, "open")]),
        ({"repo": "notes", "state": "merged"}, [(1, "merged")]),
    ],
    ids=["all", "of a repo", "in a state", "of a repo in a state"],
)
def test_pull_requests_are_listed_by_repo_and_state(
    open_forge: Callable[..., Forge],
    repositories: Path,
    filters: dict[str, str],
    listed: list[tuple[int, str]],
) -> None:
    forge = open_forge(ForgeSeed())
    push(repositories, "second")
    push(repositories, "another", branch="docs/other")
    open_change(forge)
    forge.open_pr({"repo": "notes", "branch": "docs/other", "actor_uid": "priya"})
    forge.merge({**NOTES, "actor_uid": "priya"})

    found = forge.list_pull_requests(**filters)

    assert [(pr["number"], pr["state"]) for pr in found] == listed


def test_listing_the_pull_requests_of_a_repo_the_forge_does_not_host_is_refused(forge: Forge) -> None:
    with pytest.raises(ForgeError, match="unknown repo 'elsewhere'; hosted: notes"):
        forge.list_pull_requests("elsewhere")


def test_a_diff_over_the_limit_is_cut_at_a_line_and_says_how_to_read_the_rest(
    open_forge: Callable[..., Forge],
    repositories: Path,
) -> None:
    forge = open_forge(ForgeSeed(), diff_limit_bytes=60)
    push(repositories, "second")
    opened = forge.open_pr({"repo": "notes", "branch": "docs/second", "actor_uid": "priya"})

    read = forge.read_pull_request("notes", 1)

    assert opened["diff"].startswith(read["diff"])
    assert read["diff"].endswith("\n")
    assert 0 < len(read["diff"]) <= 60
    assert (
        f"its first {len(read['diff'])} of {len(opened['diff'])} bytes: fetch the branch" in read["diff_cut"]
    )
