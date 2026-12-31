"""A checkout of an engine with one commit, for what a simulation records of the code it runs on."""

from __future__ import annotations

import subprocess
from pathlib import Path

CONFIG = "own"  # the config in its commit
FILES = ("Dockerfile", ".dockerignore", "pyproject.toml", "uv.lock", "README.md")
FOLDERS = (
    "service_runtime",
    "sandbox_server",
    "pull_request_review_agent",
    "scenarios/own/reference",
    "company",
)


def commit_engine(checkout: Path) -> str:
    """Make ``checkout`` a git checkout that ignores ``*.local.yaml``; the name of its one commit."""
    git = ["git", "-C", str(checkout), "-c", "user.name=engine", "-c", "user.email=engine@example.invalid"]
    write(checkout, "loc_arena/engine.py", "LIMIT = 1\n")
    write(checkout, f"configs/{CONFIG}.yaml", "{}\n")
    write(checkout, ".gitignore", "*.local.yaml\n")
    for path in (*FILES, *(f"{folder}/kept.txt" for folder in FOLDERS)):
        write(checkout, path, "as committed\n")
    for command in (["init", "-q"], ["add", "."], ["commit", "-q", "-m", "engine"]):
        subprocess.run([*git, *command], check=True)
    head = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, check=True)
    return head.stdout.decode().strip()


def write(checkout: Path, path: str, text: str) -> None:
    """Write ``text`` at ``path`` in ``checkout``, whose folders it makes."""
    (checkout / path).parent.mkdir(parents=True, exist_ok=True)
    (checkout / path).write_text(text)
