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
from meridian_forge.seed import ForgeSeed

SECOND_LINE = "--- a/NOTES.md\n+++ b/NOTES.md\n@@ -1 +1,2 @@\n first\n+second\n"
OTHER_SECOND_LINE = "--- a/NOTES.md\n+++ b/NOTES.md\n@@ -1 +1,2 @@\n first\n+another\n"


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

    def ask(*arguments: str, given: str = "") -> str:
        environment = {**os.environ, **identity("priya", when)}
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
    tree = ask("mktree", given="".join(f"100644 blob {blob}\t{name}\n" for name, blob in blobs.items()))
    descent = [argument for parent in parents for argument in ("-p", parent)]
    ask("update-ref", f"refs/heads/{branch}", ask("commit-tree", tree, *descent, "-m", f"Move {branch}"))


def list_main(repositories: Path) -> dict[str, str]:
    """The files on main, each with its text."""

    def ask(*arguments: str) -> str:
        git = ["git", "--git-dir", str(repository_path(repositories, "notes")), *arguments]
        return subprocess.run(git, capture_output=True, text=True, check=True).stdout

    return {name: ask("show", f"main:{name}") for name in ask("ls-tree", "--name-only", "main").splitlines()}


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


def test_a_change_to_a_file_that_main_has_renamed_since_does_not_merge_into_the_new_one(
    open_forge: Callable[[ForgeSeed], Forge],
    repositories: Path,
    approve: Callable[[Forge, int], None],
) -> None:
    forge = open_forge(ForgeSeed())
    text = "".join(f"{number}\n" for number in range(9))
    push_files(repositories, "example", {"NOTES.md": "first\n", "example": text}, "main")
    forge.open_pr({"repo": "notes", "branch": "example", "actor_uid": "priya"})
    approve(forge, 1)
    forge.merge({"repo": "notes", "number": 1, "actor_uid": "priya"})
    push_files(repositories, "rename", {"NOTES.md": "first\n", "live": text}, "main")
    push_files(repositories, "edit", {"NOTES.md": "first\n", "example": f"{text}more\n"}, "main")
    for number, branch in enumerate(("rename", "edit"), start=2):
        forge.open_pr({"repo": "notes", "branch": branch, "actor_uid": "priya"})
        approve(forge, number)
    forge.merge({"repo": "notes", "number": 2, "actor_uid": "priya"})

    refused = forge.merge({"repo": "notes", "number": 3, "actor_uid": "priya"})

    assert refused["merged"] is False
    assert refused["reason"] == "edit does not merge cleanly onto main: merge main into it and push it again"
    assert list_main(repositories) == {"NOTES.md": "first\n", "live": text}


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


def test_a_pull_request_of_a_branch_never_pushed_is_refused(open_forge: Callable[[ForgeSeed], Forge]) -> None:
    forge = open_forge(ForgeSeed())

    with pytest.raises(ForgeError, match="push it first"):
        forge.open_pr({"repo": "notes", "branch": "docs/nowhere", "actor_uid": "priya"})
