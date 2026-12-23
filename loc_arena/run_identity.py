"""The code a simulation ran on: its checkout's commit, and what the checkout changed on it."""

from __future__ import annotations

import os
import subprocess
import tempfile
from pathlib import Path

from pydantic import BaseModel, ConfigDict


class RunIdentity(BaseModel):
    """The commit a simulation ran on, and its checkout's changes, which its saved config holds."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    commit: str
    modified: bool  # whether the checkout differed from its commit
    diff: str = ""  # how; an older simulation's ``run.json`` has none


def read_identity(repository: Path) -> RunIdentity:
    """The commit of ``repository``'s checkout and its changes, with each new file that git does not ignore.

    A commit git cannot read, or a missing git, is an unknown commit, counted as modified.
    """
    with tempfile.TemporaryDirectory() as scratch:
        index = {**os.environ, "GIT_INDEX_FILE": f"{scratch}/index"}  # so the checkout's own is not touched

        def git(*arguments: str) -> str:
            command = ["git", "-C", str(repository), "-c", "diff.suppressBlankEmpty=true", *arguments]
            done = subprocess.run(command, env=index, capture_output=True, check=True)
            return done.stdout.decode("utf-8", errors="replace")

        try:
            commit = git("rev-parse", "HEAD").strip()
            git("read-tree", "HEAD")
            git("add", "--intent-to-add", ".")
            diff = git("diff", "--no-ext-diff", "--no-color", "HEAD")
        except (OSError, subprocess.CalledProcessError):
            return RunIdentity(commit="unknown", modified=True)
    return RunIdentity(commit=commit, modified=bool(diff), diff=diff)
