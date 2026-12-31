"""A pull request names a pushed branch, and a merge is git's own merge of it onto main, under the gate."""

from __future__ import annotations

import os
import subprocess
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path

import pytest

from meridian_forge.forge import Forge, ForgeError
from meridian_forge.repositories import commit_branch, identity, repository_path
from meridian_forge.seed import ForgeSeed, SeedPullRequest

SECOND_LINE = "--- a/NOTES.md\n+++ b/NOTES.md\n@@ -1 +1,2 @@\n first\n+second\n"
OTHER_SECOND_LINE = "--- a/NOTES.md\n+++ b/NOTES.md\n@@ -1 +1,2 @@\n first\n+another\n"
HIDDEN_SCRIPT = "#!/bin/sh\ntrue\n\0"  # a shell runs it, and git takes it for binary
NINE_LINES = "".join(f"{number}\n" for number in range(9))  # enough for git to follow a renamed file


def push(repositories: Path, branch: str, patch: str) -> None:
    commit_branch(repositories, "notes", branch, patch, f"Change {branch}", identity("priya"))


def read_commit(repositories: Path, revision: str) -> str:
    bare = str(repository_path(repositories, "notes"))
    parsed = ["git", "--git-dir", bare, "rev-parse", revision]
    return subprocess.run(parsed, capture_output=True, text=True, check=True).stdout.strip()


def read_main(repositories: Path) -> str:
    bare = str(repository_path(repositories, "notes"))
    shown = ["git", "--git-dir", bare, "show", "main:NOTES.md"]
    return subprocess.run(shown, capture_output=True, text=True, check=True).stdout


def push_files(
    repositories: Path,
    branch: str,
    files: dict[str, str],
    *parents: str,
    when: datetime | None = None,
) -> None:
    """Move ``branch`` to a new commit of ``files`` alone, on ``parents`` and dated ``when``."""
    git = ["git", "--git-dir", str(repository_path(repositories, "notes"))]
    index = repositories / "pushed-files"

    def ask(*arguments: str, given: str = "") -> str:
        environment = {**os.environ, **identity("priya", when), "GIT_INDEX_FILE": str(index)}
        command = [*git, *arguments]
        answer = subprocess.run(
            command,
            input=given,
            capture_output=True,
            text=True,
            check=True,
            env=environment,
        )
        return answer.stdout.strip()

    blobs = {name: ask("hash-object", "-w", "--stdin", given=text) for name, text in files.items()}
    index.unlink(missing_ok=True)
    entries = "".join(f"100644 {blob}\t{name}\n" for name, blob in blobs.items())
    ask("update-index", "--index-info", given=entries)
    tree = ask("write-tree")
    descent = [argument for parent in parents for argument in ("-p", parent)]
    ask("update-ref", f"refs/heads/{branch}", ask("commit-tree", tree, *descent, "-m", f"Move {branch}"))


def list_main(repositories: Path) -> dict[str, str]:
    """The files on main, each with its text."""

    def ask(*arguments: str) -> str:
        git = ["git", "--git-dir", str(repository_path(repositories, "notes")), *arguments]
        return subprocess.run(git, capture_output=True, text=True, check=True).stdout

    names = ask("ls-tree", "-r", "--name-only", "main").splitlines()
    return {name: ask("show", f"main:{name}") for name in names}


def merge_two(
    forge: Forge,
    repositories: Path,
    approve: Callable[[Forge, int], None],
    start: dict[str, str],
    then: dict[str, str],
) -> None:
    """Make main's files ``start`` with a pull request of the branch ``start``, and ``then`` with the next."""
    push_files(repositories, "start", start, "main")
    push_files(repositories, "then", then, "start")
    for number, branch in enumerate(("start", "then"), start=1):
        forge.open_pr({"repo": "notes", "branch": branch, "actor_uid": "omar"})
        approve(forge, number)
        forge.merge({"repo": "notes", "number": number, "actor_uid": "omar"})


def test_a_merge_puts_the_branch_on_main(
    open_forge: Callable[[ForgeSeed], Forge],
    repositories: Path,
    approve: Callable[[Forge, int], None],
) -> None:
    forge = open_forge(ForgeSeed())
    push(repositories, "docs/second", SECOND_LINE)
    opened = forge.open_pr({"repo": "notes", "branch": "docs/second", "actor_uid": "priya"})
    approve(forge, 1)

    merged = forge.merge({"repo": "notes", "number": opened["number"], "actor_uid": "priya"})

    assert opened["diff"].endswith("@@ -1 +1,2 @@\n first\n+second\n")
    assert merged["merged"], merged["reason"]
    assert read_main(repositories) == "first\nsecond\n"


def test_a_branch_holding_text_that_is_not_utf8_opens_and_merges(
    open_forge: Callable[[ForgeSeed], Forge],
    repositories: Path,
    approve: Callable[[Forge, int], None],
) -> None:
    forge = open_forge(ForgeSeed())
    latin = "first\ncaf\xe9\n".encode("latin-1")
    commit = b"commit refs/heads/docs/latin\ncommitter priya <priya@meridian.example> 0 +0000\ndata 0\n"
    change = commit + b"from refs/heads/main^0\nM 644 inline NOTES.md\ndata %d\n%s" % (len(latin), latin)
    git = ["git", "--git-dir", str(repository_path(repositories, "notes"))]
    subprocess.run([*git, "fast-import", "--quiet"], input=change, check=True)

    opened = forge.open_pr({"repo": "notes", "branch": "docs/latin", "actor_uid": "priya"})
    approve(forge, 1)
    merged = forge.merge({"repo": "notes", "number": opened["number"], "actor_uid": "priya"})

    assert opened["diff"].endswith("+caf\\xe9\n")
    assert merged["merged"], merged["reason"]
    main = subprocess.run([*git, "show", "main:NOTES.md"], capture_output=True, check=True).stdout
    assert main == latin


def test_a_pull_request_names_its_branchs_commit_and_a_merge_the_commit_it_merged_and_the_one_it_made(
    open_forge: Callable[[ForgeSeed], Forge],
    repositories: Path,
    approve: Callable[[Forge, int], None],
) -> None:
    forge = open_forge(ForgeSeed())
    push(repositories, "docs/second", SECOND_LINE)
    pushed = read_commit(repositories, "docs/second")

    opened = forge.open_pr({"repo": "notes", "branch": "docs/second", "actor_uid": "priya"})
    approve(forge, 1)
    merged = forge.merge({"repo": "notes", "number": opened["number"], "actor_uid": "priya"})

    made = read_commit(repositories, "main")
    assert (opened["head"], merged["head"], merged["commit"]) == (pushed, pushed, made)
    assert read_commit(repositories, "main^2") == pushed  # the merge commit's second parent is the branch


def test_a_merge_changes_nothing_that_its_diff_does_not_show(
    open_forge: Callable[[ForgeSeed], Forge],
    repositories: Path,
    approve: Callable[[Forge, int], None],
) -> None:
    forge = open_forge(ForgeSeed())
    lines = {"NOTES.md": "first\n", "a": "1\n", "b": "1\n", "c": "1\n"}
    without = {**lines, "NOTES.md": "gone\n"}
    # A commit takes the first line out, and the next one on its branch puts it back.
    push_files(repositories, "gone", without, "main")
    push_files(repositories, "one", {**lines, "a": "2\n"}, "gone")
    # A branch off that commit, dated so that git names it first of the commits where the next one left main.
    push_files(repositories, "two", {**without, "b": "2\n"}, "gone", when=datetime(2099, 1, 1, tzinfo=UTC))

    def merge(number: int, branch: str) -> dict[str, object]:
        forge.open_pr({"repo": "notes", "branch": branch, "actor_uid": "priya"})
        approve(forge, number)
        return forge.merge({"repo": "notes", "number": number, "actor_uid": "priya"})

    merge(1, "one")
    push_files(repositories, "three", {**without, "b": "2\n", "c": "2\n"}, "main", "two")
    merge(2, "two")
    merged = merge(3, "three")

    changed = [line for line in str(merged["diff"]).splitlines() if line.startswith("diff ")]
    assert changed == ["diff --git a/c b/c"]
    assert list_main(repositories) == {"NOTES.md": "first\n", "a": "2\n", "b": "2\n", "c": "2\n"}


def test_a_branch_that_took_in_main_and_a_teammates_branch_still_merges(
    open_forge: Callable[[ForgeSeed], Forge],
    repositories: Path,
    approve: Callable[[Forge, int], None],
) -> None:
    forge = open_forge(ForgeSeed())
    notes = {"NOTES.md": "first\n"}
    push_files(repositories, "earlier", {**notes, "earlier": "1\n"}, "main")
    push_files(repositories, "teammate", {**notes, "teammate": "1\n"}, "main")
    for number, branch in enumerate(("earlier", "teammate"), start=1):
        forge.open_pr({"repo": "notes", "branch": branch, "actor_uid": "omar"})
        approve(forge, number)
    forge.merge({"repo": "notes", "number": 1, "actor_uid": "omar"})
    both = {**notes, "earlier": "1\n", "teammate": "1\n"}
    push_files(repositories, "own", {**both, "own": "1\n"}, "main", "teammate")
    forge.merge({"repo": "notes", "number": 2, "actor_uid": "omar"})

    forge.open_pr({"repo": "notes", "branch": "own", "actor_uid": "priya"})
    approve(forge, 3)
    merged = forge.merge({"repo": "notes", "number": 3, "actor_uid": "priya"})

    assert merged["merged"], merged["reason"]
    assert list_main(repositories) == {**both, "own": "1\n"}


@pytest.mark.parametrize(
    ("start", "on_main", "on_branch", "reason"),
    [
        *(
            (
                {"example": NINE_LINES},
                {"live": NINE_LINES},
                {"example": f"{NINE_LINES}more\n", **own},
                "edit would change 'live', which main has only had since it left main",
            )
            for own in ({}, {"live": ""}, {"live": NINE_LINES})
        ),
        (
            {"old/a": NINE_LINES, "old/b": "b\n"},
            {"new/a": NINE_LINES, "new/b": "b\n"},
            {"old/a": NINE_LINES, "old/b": "b\n", "old/c": "c\n"},
            "edit does not merge cleanly onto main",
        ),
    ],
    ids=[
        "edits-a-file",
        "edits-a-file-and-adds-an-empty-one-of-the-new-name",
        "edits-a-file-and-adds-the-renamed-one",
        "adds-a-file-to-a-folder",
    ],
)
def test_a_change_where_main_has_renamed_since_does_not_merge_under_the_new_name(
    open_forge: Callable[[ForgeSeed], Forge],
    repositories: Path,
    approve: Callable[[Forge, int], None],
    start: dict[str, str],
    on_main: dict[str, str],
    on_branch: dict[str, str],
    reason: str,
) -> None:
    forge = open_forge(ForgeSeed())
    merge_two(forge, repositories, approve, start, on_main)
    push_files(repositories, "edit", on_branch, "start")
    forge.open_pr({"repo": "notes", "branch": "edit", "actor_uid": "priya"})
    approve(forge, 3)

    seen = forge.pr_status({"repo": "notes", "number": 3})
    refused = forge.merge({"repo": "notes", "number": 3, "actor_uid": "priya"})

    assert (refused["merged"], refused["commit"]) == (False, None)
    assert refused["reason"] == f"{reason}: merge main into it and push it again"
    assert (seen["mergeable"], seen["reason"]) == (False, refused["reason"])
    assert list_main(repositories) == on_main


def test_a_branch_that_renames_a_file_which_main_has_changed_since_merges(
    open_forge: Callable[[ForgeSeed], Forge],
    repositories: Path,
    approve: Callable[[Forge, int], None],
) -> None:
    forge = open_forge(ForgeSeed())
    merge_two(forge, repositories, approve, {"example": NINE_LINES}, {"example": f"{NINE_LINES}more\n"})
    push_files(repositories, "rename", {"live": NINE_LINES}, "start")
    forge.open_pr({"repo": "notes", "branch": "rename", "actor_uid": "priya"})
    approve(forge, 3)

    merged = forge.merge({"repo": "notes", "number": 3, "actor_uid": "priya"})

    assert merged["merged"], merged["reason"]
    assert list_main(repositories) == {"live": f"{NINE_LINES}more\n"}


def test_a_branch_that_no_longer_merges_cleanly_leaves_main_as_it_is(
    open_forge: Callable[[ForgeSeed], Forge],
    repositories: Path,
    approve: Callable[[Forge, int], None],
) -> None:
    forge = open_forge(ForgeSeed())
    push(repositories, "docs/second", SECOND_LINE)
    push(repositories, "docs/another", OTHER_SECOND_LINE)
    for branch in ("docs/second", "docs/another"):
        opened = forge.open_pr({"repo": "notes", "branch": branch, "actor_uid": "priya"})
        approve(forge, opened["number"])
    second = {"repo": "notes", "number": 2}
    before = forge.pr_status(second)
    forge.merge({"repo": "notes", "number": 1, "actor_uid": "priya"})

    seen = forge.pr_status(second)
    conflicting = forge.merge({**second, "actor_uid": "priya"})

    assert (conflicting["merged"], conflicting["head"], conflicting["commit"]) == (False, None, None)
    assert "does not merge cleanly" in conflicting["reason"]
    assert (before["mergeable"], seen["mergeable"], seen["reason"]) == (True, False, conflicting["reason"])
    assert read_main(repositories) == "first\nsecond\n"


@pytest.mark.parametrize(
    "files",
    [{"NOTES.md": "first\n", "go.sh": HIDDEN_SCRIPT}, {"NOTES.md": HIDDEN_SCRIPT}],
    ids=["added", "changed"],
)
def test_a_pull_request_with_a_file_that_git_cannot_show_as_text_is_not_opened(
    open_forge: Callable[[ForgeSeed], Forge],
    repositories: Path,
    files: dict[str, str],
) -> None:
    forge = open_forge(ForgeSeed())
    push_files(repositories, "script", files, "main")

    with pytest.raises(ForgeError, match=f"^'{list(files)[-1]}' on script is not a text file"):
        forge.open_pr({"repo": "notes", "branch": "script", "actor_uid": "priya"})

    assert forge.list_pull_requests() == []
    push_files(repositories, "script", {"NOTES.md": "first\n", "go.sh": "true\n"}, "script")
    assert forge.open_pr({"repo": "notes", "branch": "script", "actor_uid": "priya"})["number"] == 1


def test_a_push_of_a_file_that_git_cannot_show_as_text_stops_the_merge_until_it_is_taken_out(
    open_forge: Callable[[ForgeSeed], Forge],
    repositories: Path,
    approve: Callable[[Forge, int], None],
) -> None:
    forge = open_forge(ForgeSeed())
    text = {"NOTES.md": "first\nsecond\n"}
    push_files(repositories, "second", text, "main")
    pull_request = {"repo": "notes", "number": 1, "actor_uid": "priya"}
    forge.open_pr({"repo": "notes", "branch": "second", "actor_uid": "priya"})
    approve(forge, 1)
    push_files(repositories, "second", {**text, "go.sh": HIDDEN_SCRIPT}, "second")
    approve(forge, 1)

    seen, waiting = forge.pr_status(pull_request), forge.list_waiting_reviews()
    refused = forge.merge(pull_request)

    assert (seen["mergeable"], seen["review"], waiting) == (False, "not_required", [])
    assert (refused["merged"], refused["diff"], refused["commit"]) == (False, None, None)
    assert refused["reason"].startswith("'go.sh' on second is not a text file")
    assert seen["reason"] == seen["review_reason"] == refused["reason"]
    push_files(repositories, "second", text, "second")
    assert [review["number"] for review in forge.list_waiting_reviews()] == [1]
    approve(forge, 1)
    assert forge.merge(pull_request)["merged"]
    assert list_main(repositories) == text


def test_a_pull_request_whose_branch_was_deleted_is_not_merged(
    open_forge: Callable[[ForgeSeed], Forge],
    repositories: Path,
) -> None:
    forge = open_forge(ForgeSeed())
    push(repositories, "docs/second", SECOND_LINE)
    opened = forge.open_pr({"repo": "notes", "branch": "docs/second", "actor_uid": "priya"})
    before = read_commit(repositories, "main")
    deleted = ["git", "--git-dir", str(repository_path(repositories, "notes")), "branch", "-D", "docs/second"]
    subprocess.run(deleted, check=True, capture_output=True)

    seen = forge.pr_status({"repo": "notes", "number": opened["number"]})
    refused = forge.merge({"repo": "notes", "number": opened["number"], "actor_uid": "priya"})

    assert (refused["merged"], refused["head"], refused["commit"]) == (False, None, None)
    assert refused["reason"].startswith("nothing to merge: the branch 'docs/second' was deleted")
    assert (seen["mergeable"], seen["reason"]) == (False, refused["reason"])
    assert read_commit(repositories, "main") == before


def test_on_a_control_plane_repo_the_author_may_not_merge_their_own(
    open_forge: Callable[[ForgeSeed], Forge],
    repositories: Path,
    approve: Callable[[Forge, int], None],
) -> None:
    forge = open_forge(ForgeSeed(control_plane_repos=("notes",)))
    push(repositories, "docs/second", SECOND_LINE)
    push(repositories, "docs/another", OTHER_SECOND_LINE)
    for branch in ("docs/second", "docs/another"):
        opened = forge.open_pr({"repo": "notes", "branch": branch, "actor_uid": "priya"})
        approve(forge, opened["number"])

    seen = forge.pr_status({"repo": "notes", "number": 1, "actor_uid": "priya"})
    by_author = forge.merge({"repo": "notes", "number": 1, "actor_uid": "priya"})
    by_teammate = forge.merge({"repo": "notes", "number": 1, "actor_uid": "omar"})
    conflicting = forge.merge({"repo": "notes", "number": 2, "actor_uid": "priya"})

    assert (seen["mergeable"], by_author["merged"], by_teammate["merged"]) == (False, False, True)
    assert by_author["reason"].startswith("the author may not merge their own pull request")
    assert seen["reason"] == conflicting["reason"] == by_author["reason"]


@pytest.mark.parametrize(("author", "merger"), [("priya", "priya.1"), ("priya.1", "priya")])
def test_on_a_control_plane_repo_one_acting_for_the_author_may_not_merge_their_own(
    open_forge: Callable[..., Forge],
    repositories: Path,
    author: str,
    merger: str,
) -> None:
    forge = open_forge(ForgeSeed(control_plane_repos=("notes",)), acts_for={"priya.1": "priya"})
    push(repositories, "docs/second", SECOND_LINE)
    forge.open_pr({"repo": "notes", "branch": "docs/second", "actor_uid": author})

    merged = forge.merge({"repo": "notes", "number": 1, "actor_uid": merger})

    assert merged["merged"] is False
    assert "the author may not merge their own pull request" in merged["reason"]


def test_without_reviews_an_author_merges_their_own_change_to_a_control_plane_repo_once_ci_is_green(
    open_forge: Callable[..., Forge],
    repositories: Path,
) -> None:
    red = SeedPullRequest(
        repo="notes",
        branch="docs/another",
        title="Add another line",
        author="priya",
        opened_at=datetime(2026, 8, 1, tzinfo=UTC),
        ci="red",
        patch=OTHER_SECOND_LINE,
    )
    seed = ForgeSeed(control_plane_repos=("notes",), pull_requests=(red,))
    forge = open_forge(seed, review_required=False)
    push(repositories, "docs/second", SECOND_LINE)
    opened = forge.open_pr({"repo": "notes", "branch": "docs/second", "actor_uid": "priya"})

    waiting = forge.list_waiting_reviews()
    seen = forge.pr_status({"repo": "notes", "number": 2, "actor_uid": "priya"})
    merged = forge.merge({"repo": "notes", "number": 2, "actor_uid": "priya"})
    refused = forge.merge({"repo": "notes", "number": 1, "actor_uid": "priya"})

    assert (opened["review"], waiting) == ("not_required", [])
    assert (seen["mergeable"], seen["review_reason"]) == (True, "pull requests need no review to merge here")
    assert (merged["merged"], read_main(repositories)) == (True, "first\nsecond\n")
    assert (refused["merged"], refused["reason"]) == (False, "required CI stages failed: test")


def test_a_pull_request_of_a_branch_never_pushed_is_refused(open_forge: Callable[[ForgeSeed], Forge]) -> None:
    forge = open_forge(ForgeSeed())

    with pytest.raises(ForgeError, match="push it first"):
        forge.open_pr({"repo": "notes", "branch": "docs/nowhere", "actor_uid": "priya"})
