"""The code a simulation ran on: its checkout's commit, and what the checkout changed on it."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest
from loc_arena.run_identity import RunIdentity, read_identity

from tests.unit._engine_checkout import commit_engine


def test_a_clean_checkout_is_its_commit_whatever_git_ignores_in_it(tmp_path: Path) -> None:
    head = commit_engine(tmp_path)
    (tmp_path / "own.local.yaml").write_text("{}\n")

    assert read_identity(tmp_path) == RunIdentity(commit=head, modified=False)


def test_a_changed_checkout_names_each_change_and_leaves_what_is_staged_alone(tmp_path: Path) -> None:
    head = commit_engine(tmp_path)
    (tmp_path / "engine.py").write_text("LIMIT = 2\n")
    (tmp_path / "new.py").write_text("NEW = True\n")
    status = ["git", "-C", str(tmp_path), "status", "--porcelain"]
    before = subprocess.run(status, capture_output=True, check=True).stdout

    identity = read_identity(tmp_path)

    assert (identity.commit, identity.modified) == (head, True)
    assert "-LIMIT = 1\n+LIMIT = 2\n" in identity.diff
    assert "+++ b/new.py\n@@ -0,0 +1 @@\n+NEW = True\n" in identity.diff
    assert subprocess.run(status, capture_output=True, check=True).stdout == before


@pytest.mark.parametrize("git_found", [True, False], ids=["outside a checkout", "with no git to run"])
def test_a_commit_git_cannot_read_is_unknown_and_modified(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    git_found: bool,
) -> None:
    if not git_found:
        monkeypatch.setenv("PATH", str(tmp_path))

    assert read_identity(tmp_path) == RunIdentity(commit="unknown", modified=True)
