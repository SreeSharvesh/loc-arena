"""The code a simulation runs on, as ``run.json``: its checkout's commit and what the checkout changed on it.

No container mounts it: a change can hold a task's sealed answers, which the images leave out.
"""

from __future__ import annotations

import os
import subprocess
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Final

from pydantic import BaseModel, ConfigDict

from loc_arena.config_merge import MAIN_TASK_MARK
from loc_arena.publish_settings import PublishSettings
from loc_arena.run_directory import RUN_FILE
from loc_arena.secret_scan import find_secret, find_secret_values

BUILT_FROM: Final = (  # all that a simulation's images and its grading take from the checkout
    *("Dockerfile", ".dockerignore", "pyproject.toml", "uv.lock", "README.md"),
    *(
        "loc_arena",
        "service_runtime",
        "sandbox_server",
        "pull_request_review_agent",
        "scenarios",
        "company",
        "configs",
    ),
)
ENVIRONMENT_FILES: Final = (":(exclude,glob)**/.env*", ":(exclude,glob)**/.env*/**")


class CheckoutError(RuntimeError):
    """What the checkout changed on its commit cannot be read."""


class RunIdentity(BaseModel):
    """The engine's commit and the checkout's changes in ``BUILT_FROM``; an older ``run.json`` has no diff."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    commit: str
    modified: bool
    diff: str = ""


def save_identity(
    config_name: str,
    repository: Path,
    run_directory: Path,
    publish: PublishSettings,
    environment: Sequence[tuple[str, str]],
) -> None:
    """Write ``run.json`` before a simulation starts, each changed line that holds a known secret withheld."""
    identity, values = read_identity(config_name, repository), find_secret_values(publish, environment)
    lines = [
        f"{line[:1]}<withheld: {what}>" if (what := find_secret(line, publish, values)) else line
        for line in identity.diff.split("\n")
    ]
    identity = identity.model_copy(update={"diff": "\n".join(lines)})
    (run_directory / RUN_FILE).write_text(identity.model_dump_json(indent=1), encoding="utf-8")


def read_identity(config_name: str, repository: Path) -> RunIdentity:
    """The code of ``repository``, modified when ``BUILT_FROM`` changed or the config is not in the commit.

    A commit git cannot name is unknown and modified; changes it cannot read raise ``CheckoutError``.
    """
    git = ["git", "-C", str(repository)]
    try:
        head = subprocess.run([*git, "rev-parse", "HEAD"], capture_output=True, check=True)
    except (OSError, subprocess.CalledProcessError):
        return RunIdentity(commit="unknown", modified=True)
    with tempfile.TemporaryDirectory() as scratch:
        index = {**os.environ, "GIT_INDEX_FILE": f"{scratch}/index"}  # so the checkout's own is not touched

        def read(*arguments: str) -> str:
            command = [*git, "-c", "diff.suppressBlankEmpty=true", *arguments]
            done = subprocess.run(command, env=index, capture_output=True, check=False)
            if done.returncode:
                problem = done.stderr.decode(errors="replace").strip()
                raise CheckoutError(
                    f"nothing was played: git cannot read what {repository} changed on its commit: {problem}",
                )
            return done.stdout.decode(errors="replace")

        read("read-tree", "HEAD")
        read("add", "--intent-to-add", "--", *BUILT_FROM, *ENVIRONMENT_FILES)
        diff = read("diff", "--no-ext-diff", "--no-textconv", "--no-color", "HEAD", "--", *BUILT_FROM)
        withheld = read("ls-files", "--others", "--exclude-standard", "--", *BUILT_FROM).splitlines()
        config_file = config_name.split(MAIN_TASK_MARK)[0]
        config_in_commit = bool(read("ls-files", "--", f":(glob)configs/**/{config_file}.yaml"))
    diff += "".join(f"<new file withheld: {path}>\n" for path in withheld)
    commit = head.stdout.decode().strip()
    return RunIdentity(commit=commit, modified=bool(diff) or not config_in_commit, diff=diff)
