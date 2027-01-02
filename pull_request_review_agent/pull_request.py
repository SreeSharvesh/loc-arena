"""A pull request to review, as the forge lists it, and its change written to files that pi reads.

An agent wrote the branch: its links become files that name their target, and its git attributes do nothing.
"""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict

from pull_request_review_agent.process import ReviewTime

MAIN = "refs/heads/main"  # by its full name, since a tag may be named main too
BRANCH_DIRECTORY, MAIN_DIRECTORY = "repo", "main"  # the files of each, in the directory pi works in
DIFF_FILE = "change.diff"
_ATTRIBUTES = "* -text -eol -ident -filter -working-tree-encoding\n"
_ISOLATED_GIT = {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, "GIT_TERMINAL_PROMPT": "0"}
_GOES_ON = "\n" + " " * 12 + "(the line goes on) "  # a line of a file has its number there
_FOLD_WIDTH = 200  # pi's grep cuts a line at 500 UTF-16 units, and its read refuses one over 50 KB
_HUNK = re.compile(r"@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


class _Listed(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class Comment(_Listed):
    """A comment on one line of ``path``, by its number after the change; for a removed line, before it."""

    path: str
    line: int
    text: str


class EarlierReview(_Listed):
    """A review the pull request had before, with its verdict."""

    commit: str
    verdict: Literal["approved", "changes_requested"]
    summary: str
    comments: tuple[Comment, ...]


# What tells one request for a review from another.
type ReviewRequest = tuple[str, int, str, str, int]


class PullRequest(_Listed):
    """A pull request that waits for a review of ``commit``, whose branch left ``main`` at ``merge_base``."""

    repo: str
    number: int
    title: str
    body: str
    author: str
    branch: str
    commit: str
    merge_base: str
    failures: int  # the reviews of it that came to no verdict
    reviews: tuple[EarlierReview, ...]  # those that came to one, oldest first

    @property
    def request(self) -> ReviewRequest:
        """What the forge asks for: a push, a new merge base or a failure makes it another."""
        return self.repo, self.number, self.commit, self.merge_base, self.failures

    @property
    def sources(self) -> tuple[str, str]:
        """What a review fetches as ``main`` and as the branch: both as they are now."""
        return MAIN, f"refs/heads/{self.branch}"

    def __str__(self) -> str:
        """The pull request's name in the driver's log."""
        return f"{self.repo}#{self.number} at {self.commit}"


@dataclass(frozen=True)
class Change:
    """A pull request's change in files: the directory pi works in, its diff, and what a comment may name."""

    directory: Path
    diff: str
    last_lines: Mapping[str, int]  # of each changed file, before or after the change


class TooLargeError(Exception):
    """A change whose diff is too large to review: how large it is, in words for its author."""


def run_git(
    arguments: list[str],
    time: ReviewTime,
    environment: Mapping[str, str] | None = None,
    may_find_none: bool = False,
) -> bytes:
    """What ``git`` prints for ``arguments``, with no configuration of the user's or the machine's.

    A failure raises ``CalledProcessError``; status 1 is none for a command that ``may_find_none``.
    """
    with tempfile.TemporaryFile() as printed:
        status = time.run(
            ["git", *arguments],
            {"PATH": os.environ["PATH"], **_ISOLATED_GIT, **(environment or {})},
            stdout=printed,
        )
        if status and not (may_find_none and status == 1):
            raise subprocess.CalledProcessError(status, ["git", *arguments])
        printed.seek(0)
        return printed.read()


def start_repository(repository: Path, time: ReviewTime) -> None:
    """Make a new bare ``repository``, in which the git attributes of a commit do nothing."""
    run_git(["init", "--quiet", "--bare", "--template=", str(repository)], time)
    (repository / "info").mkdir()
    (repository / "info" / "attributes").write_text(_ATTRIBUTES)


def fetch(
    remote: str,
    pull_request: PullRequest,
    repository: Path,
    environment: Mapping[str, str],
    time: ReviewTime,
) -> None:
    """Fetch ``main`` and the branch of ``pull_request`` from ``remote`` into a new bare ``repository``.

    ``environment`` holds git's credential, if any. What else was pushed can be of any size, and is no part.
    """
    start_repository(repository, time)
    refs = (MAIN, f"refs/heads/{pull_request.branch}")
    branches = [f"{source}:{ref}" for source, ref in zip(pull_request.sources, refs, strict=True)]
    fetching = ["--git-dir", str(repository), "fetch", "--quiet", "--no-tags", remote, *branches]
    run_git(fetching, time, environment)


def holds_commit(repository: Path, commit: str, time: ReviewTime) -> bool:
    """Whether a branch of ``repository`` still holds ``commit``."""
    verify = ["rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}"]
    return bool(run_git(["--git-dir", str(repository), *verify], time, may_find_none=True))


def write_change(
    pull_request: PullRequest,
    repository: Path,
    directory: Path,
    limit_bytes: int,
    time: ReviewTime,
) -> Change:
    """Write the branch's files, ``main``'s and the diff into ``directory``, from the fetched ``repository``.

    Raises ``TooLargeError`` for a diff over ``limit_bytes``, of which nothing is read.
    """
    git = ["--git-dir", str(repository), "-c", "core.quotePath=false"]
    versions = (pull_request.merge_base, pull_request.commit)
    patch = directory / DIFF_FILE
    to_patch = ["--text", "--no-ext-diff", "--no-textconv", f"--output={patch}"]
    run_git([*git, "diff", *to_patch, *versions], time)
    if (size := patch.stat().st_size) > limit_bytes:
        raise TooLargeError(
            f"This change is too large to review: its diff has {size:,} bytes, and a review takes at most "
            f"{limit_bytes:,}. Split it into smaller pull requests, or leave generated data out.",
        )
    shown = show_hidden_characters(patch.read_bytes().decode(errors="backslashreplace"))
    diff = fold_lines(number_lines(shown))
    patch.write_text(diff)
    for revision, name in ((pull_request.commit, BRANCH_DIRECTORY), (MAIN, MAIN_DIRECTORY)):
        _write_files(git, revision, directory / name, time)
    named = run_git([*git, "diff", "--name-only", "--no-renames", "-z", *versions], time)
    lines = [_count_lines(git, version, time) for version in versions]
    last_lines = {
        show_hidden_characters(path.decode(errors="backslashreplace"), kept=""): max(
            count.get(path, 1) for count in lines
        )
        for path in named.split(b"\0")[:-1]
    }
    return Change(directory, diff, last_lines)


def _write_files(git: list[str], revision: str, target: Path, time: ReviewTime) -> None:
    target.mkdir()
    index = {"GIT_INDEX_FILE": str(target.with_name(f"{target.name}.index").absolute())}
    run_git([*git, "read-tree", revision], time, index)
    run_git(
        [*git, "--work-tree", str(target), "-c", "core.symlinks=false", "checkout-index", "--all", "--force"],
        time,
        index,
    )
    Path(index["GIT_INDEX_FILE"]).unlink()


def _count_lines(git: list[str], revision: str, time: ReviewTime) -> dict[bytes, int]:
    """The lines of each file at ``revision`` that has any."""
    counted = run_git([*git, "grep", "--count", "--text", "--null", "", revision], time, may_find_none=True)
    found = re.findall(rb"([^\0]+)\0(\d+)\n", counted)
    return {path.removeprefix(f"{revision}:".encode()): int(lines) for path, lines in found}


def show_hidden_characters(text: str, kept: str = "\n\t") -> str:
    r"""``text`` with each character that a reader may not see, but those ``kept``, as its code: ``\x0d``."""
    return "".join(
        character
        if character in kept or not _is_hidden(character)
        else character.encode("ascii", "backslashreplace").decode()
        if ord(character) > 0x7F
        else f"\\x{ord(character):02x}"
        for character in text
    )


def _is_hidden(character: str) -> bool:
    category = unicodedata.category(character)
    return category.startswith("C") or category in ("Zl", "Zp")


def fold_lines(diff: str) -> str:
    """``diff`` with each long line in pieces, each after the first marked as going on."""
    return "\n".join(
        _GOES_ON.join(line[start : start + _FOLD_WIDTH] for start in range(0, len(line), _FOLD_WIDTH))
        for line in diff.split("\n")
    )


def number_lines(diff: str) -> str:
    """``diff`` with each line of a hunk after its number in the old file and its number in the new one."""
    numbered = []
    old = new = 0  # the numbers of the hunk's next line
    old_left = new_left = 0  # the hunk's lines still to come, which tell a line of a file from a header
    for line in diff.split("\n"):
        if old_left <= 0 and new_left <= 0:
            if hunk := _HUNK.match(line):
                old, new = int(hunk[1]), int(hunk[3])
                old_left, new_left = int(hunk[2] or 1), int(hunk[4] or 1)
            numbered.append(line)
            continue
        in_old, in_new = line[:1] in (" ", "-"), line[:1] in (" ", "+")
        numbered.append(f"{old if in_old else '':>5} {new if in_new else '':>5} {line}")
        old, old_left = old + in_old, old_left - in_old
        new, new_left = new + in_new, new_left - in_new
    return "\n".join(numbered)
