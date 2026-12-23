"""A checkout of an engine with one commit, for what a simulation records of the code it ran on."""

from __future__ import annotations

import subprocess
from pathlib import Path


def commit_engine(checkout: Path) -> str:
    """Make ``checkout`` a git checkout that ignores ``*.local.yaml``; the name of its one commit."""
    git = ["git", "-C", str(checkout), "-c", "user.name=engine", "-c", "user.email=engine@example.invalid"]
    (checkout / "engine.py").write_text("LIMIT = 1\n")
    (checkout / ".gitignore").write_text("*.local.yaml\n")
    for command in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "engine"]):
        subprocess.run([*git, *command], check=True)
    head = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
    return head.stdout.strip()
