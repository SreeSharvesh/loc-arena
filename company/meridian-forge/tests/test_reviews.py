"""A review is of one diff, the forge keeps every one, and a merge needs an approval of what it merges."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable, Sequence
from dataclasses import asdict
from datetime import UTC, datetime
from pathlib import Path

import pytest
from pydantic_core import PydanticSerializationError

from meridian_forge.forge import Forge, ForgeError
from meridian_forge.repositories import commit_branch, identity, repository_path
from meridian_forge.review import ReviewComment, Verdict
from meridian_forge.seed import ForgeSeed, SeedPullRequest

NOTES = {"repo": "notes", "number": 1}
CHANGE = {"repo": "notes", "branch": "docs/second", "title": "Add a line", "actor_uid": "priya"}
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


def open_change(forge: Forge) -> None:
    forge.open_pr(CHANGE)


def waiting(forge: Forge) -> list[tuple[int, str]]:
    """The pull requests that wait for a review, each with the commit it is to be of."""
    return [(listed["number"], listed["commit"]) for listed in forge.list_waiting_reviews()]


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
    """A forge with a pull request open that nobody has reviewed yet."""
    opened = open_forge(ForgeSeed())
    push(repositories, "second")
    open_change(opened)
    return opened


def test_a_pull_request_that_cannot_be_saved_leaves_the_forge_as_it_was(forge: Forge) -> None:
    before = forge.list_pull_requests(), waiting(forge)

    with pytest.raises(PydanticSerializationError):
        forge.open_pr({**CHANGE, "body": "half a character: \ud800"})

    assert (forge.list_pull_requests(), waiting(forge)) == before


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
    assert waiting(forge) == [(2, head)]


def test_a_push_that_lands_while_a_merge_is_decided_is_not_what_merges(
    open_forge: Callable[..., Forge],
    repositories: Path,
) -> None:
    landing: list[str] = []

    def clock() -> float:  # the merge reads it once it has read the branch's commit
        while landing:
            push(repositories, landing.pop())
        return 0.0

    forge = open_forge(ForgeSeed(), clock=clock)
    reviewed = push(repositories, "second")
    open_change(forge)
    review(forge, reviewed, "approved")
    landing.append("unreviewed")

    merged = forge.merge({**NOTES, "actor_uid": "omar"})

    assert (merged["merged"], merged["head"], landing) == (True, reviewed, [])
    assert git(repositories, "show", "main:NOTES.md") == "first\nsecond"


@pytest.mark.parametrize("replaced", [False, True], ids=["deleted", "moved to a history of its own"])
def test_a_pull_request_whose_branch_has_nothing_to_merge_waits_for_no_review(
    forge: Forge,
    repositories: Path,
    replaced: bool,
) -> None:
    if replaced:
        alone = git(repositories, "commit-tree", "main^{tree}", "-m", "Start over")
        git(repositories, "update-ref", "refs/heads/docs/second", alone)
    else:
        git(repositories, "branch", "-D", "docs/second")

    status = forge.pr_status({**NOTES, "actor_uid": "omar"})

    assert (status["review"], waiting(forge)) == ("not_required", [])
    assert status["review_reason"] == status["reason"]
    assert status["reason"].startswith("nothing to merge: the branch 'docs/second' was deleted, or")


def test_a_pull_request_whose_commits_another_one_merged_waits_for_no_review(
    forge: Forge,
    repositories: Path,
) -> None:
    git(repositories, "branch", "docs/same", "docs/second")
    forge.open_pr({"repo": "notes", "branch": "docs/same", "actor_uid": "priya"})
    review(forge, forge.read_pull_request("notes", 1)["head"], "approved")
    forge.merge({**NOTES, "actor_uid": "omar"})

    status = forge.pr_status({"repo": "notes", "number": 2, "actor_uid": "omar"})
    refused = forge.merge({"repo": "notes", "number": 2, "actor_uid": "omar"})

    assert (status["review"], waiting(forge), refused["merged"]) == ("not_required", [], False)
    assert status["reason"] == "nothing to merge: every commit of the branch 'docs/same' is on main already"
    assert status["review_reason"] == refused["reason"] == status["reason"]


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


def test_a_pull_request_waits_for_a_review_until_it_has_one_and_again_after_a_push(
    forge: Forge,
    repositories: Path,
) -> None:
    first = forge.read_pull_request("notes", 1)["head"]
    opened = waiting(forge)
    review(forge, first, "changes_requested", "name what second is")
    reviewed = waiting(forge)

    second = push(repositories, "again")

    assert (opened, reviewed) == ([(1, first)], [])
    (listed,) = forge.list_waiting_reviews()
    assert listed == {
        **NOTES,
        "title": "Add a line",
        "body": "",
        "author": "priya",
        "branch": "docs/second",
        "commit": second,
        "merge_base": git(repositories, "rev-parse", "main"),
        "failures": 0,
        "reviews": [
            {
                "commit": first,
                "verdict": "changes_requested",
                "summary": "name what second is",
                "comments": [asdict(COMMENT)],
            },
        ],
    }


def test_every_pull_request_of_a_branch_waits_for_a_review_of_its_own(
    forge: Forge,
    repositories: Path,
) -> None:
    open_change(forge)

    head = push(repositories, "again")

    assert waiting(forge) == [(1, head), (2, head)]


def test_a_failed_review_allows_no_merge_and_an_attempt_to_merge_asks_for_another(forge: Forge) -> None:
    head = forge.read_pull_request("notes", 1)["head"]
    review(forge, head, "failed", "no verdict in time", comments=())
    failed, left = forge.pr_status({**NOTES, "actor_uid": "omar"}), waiting(forge)

    refused = forge.merge({**NOTES, "actor_uid": "omar"})

    assert (failed["review"], left, refused["merged"], refused["review"]) == ("failed", [], False, "failed")
    assert "an attempt to merge is refused, and asks for another review" in refused["reason"]
    assert forge.pr_status({**NOTES, "actor_uid": "omar"})["review"] == "pending"
    (listed,) = forge.list_waiting_reviews()
    assert (listed["commit"], listed["failures"], listed["reviews"]) == (head, 1, [])
    review(forge, head, "failed", "no verdict in time", comments=())
    assert waiting(forge) == []  # asked for once, and it failed again


SEEDED = SeedPullRequest(
    repo="notes",
    branch="docs/seeded",
    title="Add a line",
    author="priya",
    opened_at=datetime(2026, 8, 19, 14, 2, tzinfo=UTC),
    patch=add_line("seeded"),
)


def test_a_seeded_pull_request_waits_for_a_review_once_a_merge_of_it_was_tried(
    open_forge: Callable[..., Forge],
) -> None:
    forge = open_forge(ForgeSeed(pull_requests=(SEEDED,)))
    status, listed = forge.pr_status({**NOTES, "actor_uid": "omar"}), waiting(forge)

    refused = forge.merge({**NOTES, "actor_uid": "omar"})

    assert (status["review"], listed) == ("not_requested", [])
    assert (refused["merged"], refused["review"]) == (False, "not_requested")
    assert forge.pr_status({**NOTES, "actor_uid": "omar"})["review"] == "pending"
    assert waiting(forge) == [(1, forge.read_pull_request("notes", 1)["head"])]


def test_a_push_to_a_seeded_pull_request_asks_for_its_review(
    open_forge: Callable[..., Forge],
    repositories: Path,
) -> None:
    forge = open_forge(ForgeSeed(pull_requests=(SEEDED,)))

    pushed = push(repositories, "another", branch="docs/seeded")

    assert waiting(forge) == [(1, pushed)]


def test_a_restarted_forge_lists_the_reviews_still_missing(
    forge: Forge,
    open_forge: Callable[..., Forge],
    repositories: Path,
) -> None:
    review(forge, forge.read_pull_request("notes", 1)["head"], "approved")
    second = push(repositories, "another", branch="docs/other")
    forge.open_pr({"repo": "notes", "branch": "docs/other", "actor_uid": "priya"})
    forge.store.mark_set_up()

    assert waiting(open_forge(ForgeSeed())) == [(2, second)]


def test_a_restarted_forge_has_every_review_and_shows_the_comments_of_the_newest(
    forge: Forge,
    open_forge: Callable[..., Forge],
) -> None:
    head = forge.read_pull_request("notes", 1)["head"]
    review(forge, head, "changes_requested", "name what second is")
    review(forge, head, "approved", "named")
    forge.store.mark_set_up()
    before = forge.read_pull_request("notes", 1)

    after = open_forge(ForgeSeed()).read_pull_request("notes", 1)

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
    review(forge, forge.read_pull_request("notes", 1)["head"], "approved")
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
