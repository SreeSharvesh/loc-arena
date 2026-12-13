"""The docstring check caps changed docstrings, ratcheting longer ones from the Git base."""

from __future__ import annotations

import subprocess
import sys
import textwrap
from pathlib import Path

import pytest

CHECK = Path(__file__).resolve().parents[2] / "scripts" / "check_docstrings.py"
SETTINGS = '[tool.check-docstrings]\nmax-lines = 4\npaths = ["loc_arena/"]\n'


def git(repository: Path, *arguments: str) -> str:
    return subprocess.check_output(
        ["git", "-c", "user.name=CI Test", "-c", "user.email=ci@example.invalid", *arguments],
        cwd=repository,
        text=True,
    ).strip()


def function(lines: int) -> str:
    return f'def run() -> None:\n    """Run.{"\nMore." * (lines - 1)}"""\n'


def commit(repository: Path, files: dict[str, str]) -> None:
    for name, text in files.items():
        path = repository / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    git(repository, "add", "--all")
    git(repository, "commit", "--quiet", "-m", "change")


def check(repository: Path, base: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, str(CHECK), "--base", base],
        cwd=repository,
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.fixture
def repository(tmp_path: Path) -> Path:
    git(tmp_path, "init", "--quiet")
    commit(tmp_path, {"pyproject.toml": SETTINGS})
    return tmp_path


@pytest.mark.parametrize(
    ("before", "after", "fails"),
    [(None, 4, False), (None, 5, True), (6, 6, False), (6, 7, True), (6, 5, False)],
)
def test_a_changed_docstring_fails_over_the_cap_unless_the_base_had_it_as_long(
    repository: Path,
    before: int | None,
    after: int,
    fails: bool,
) -> None:
    commit(repository, {"loc_arena/a.py": "X = 1\n" + (function(before) if before else "")})
    base = git(repository, "rev-parse", "HEAD")
    commit(repository, {"loc_arena/a.py": "X = 2\n" + function(after)})

    result = check(repository, base)

    assert result.returncode == int(fails), result.stdout
    assert ("loc_arena/a.py:3: run docstring is" in result.stdout) is fails


@pytest.mark.parametrize(
    "files",
    [
        {"loc_arena/a.py": "X = 1\n", "loc_arena/b.py": function(6)},
        {"loc_arena/a.py": "class Job:\n" + textwrap.indent(function(6), "    ")},
        {"loc_arena/a.py": "X = 1\n", "company/b.py": function(9)},
    ],
    ids=["moved to another file", "moved into a class", "outside the checked paths"],
)
def test_a_long_docstring_passes_when_moved_or_outside_the_checked_paths(
    repository: Path,
    files: dict[str, str],
) -> None:
    commit(repository, {"loc_arena/a.py": function(6)})
    base = git(repository, "rev-parse", "HEAD")
    commit(repository, files)

    result = check(repository, base)

    assert result.returncode == 0, result.stdout
