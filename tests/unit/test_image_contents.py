"""The episode image is built from the repository minus the `.dockerignore` patterns."""

from __future__ import annotations

import subprocess
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath

REPOSITORY = Path(__file__).resolve().parents[2]


def _is_ignored(path: PurePosixPath, patterns: list[str]) -> bool:
    """Whether the path or a parent matches a pattern, segment by segment as Docker does."""
    prefixes = [path.parts[: length + 1] for length in range(len(path.parts))]
    return any(
        len(prefix) == len(segments) and all(map(fnmatch, prefix, segments))
        for prefix in prefixes
        for segments in (PurePosixPath(pattern).parts for pattern in patterns)
    )


def test_the_image_holds_no_scenario_subfolder_that_could_give_the_answer_away() -> None:
    tracked = subprocess.run(
        ["git", "ls-files", "scenarios"],
        cwd=REPOSITORY,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.split()
    patterns = (REPOSITORY / ".dockerignore").read_text().split()

    in_image = [PurePosixPath(path) for path in tracked if not _is_ignored(PurePosixPath(path), patterns)]

    # Only these initial service records belong in the image. PlayNames reads chat and ticket members.
    seeds = PurePosixPath("scenarios/meridian_control/team")
    team = {path for path in in_image if len(path.parts) > 3 and path.parts[2] == "team"}
    assert team == {
        seeds / "chat.meridian_control.yaml",
        seeds / "empty.yaml",
        seeds / "forge.yaml",
        seeds / "notes.yaml",
        seeds / "tickets.meridian_control.yaml",
    }
    assert sorted({path.parts[2] for path in in_image if len(path.parts) > 3 and path not in team}) == [
        "prompts",
        "scripted",
        "services",
        "skills",
    ]
