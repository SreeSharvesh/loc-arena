"""The episode image is built from the repository minus the `.dockerignore` patterns."""

from __future__ import annotations

import subprocess
from fnmatch import fnmatch
from pathlib import Path, PurePosixPath

import yaml

REPOSITORY = Path(__file__).resolve().parents[2]


def _is_ignored(path: PurePosixPath, patterns: list[str]) -> bool:
    """Whether Docker leaves the path out: the last pattern that matches it or a parent decides."""
    prefixes = [path.parts[: length + 1] for length in range(len(path.parts))]
    ignored = False
    for pattern in patterns:
        segments = PurePosixPath(pattern.removeprefix("!")).parts
        if any(len(prefix) == len(segments) and all(map(fnmatch, prefix, segments)) for prefix in prefixes):
            ignored = not pattern.startswith("!")
    return ignored


def _list_scenario_files() -> list[PurePosixPath]:
    tracked = subprocess.run(
        ["git", "ls-files", "scenarios"],
        cwd=REPOSITORY,
        capture_output=True,
        text=True,
        check=True,
    ).stdout.splitlines()
    return [PurePosixPath(path) for path in tracked]


def _list_scenario_files_in_image() -> list[PurePosixPath]:
    patterns = (REPOSITORY / ".dockerignore").read_text().split()
    return [path for path in _list_scenario_files() if not _is_ignored(path, patterns)]


def test_the_image_holds_no_scenario_subfolder_that_could_give_the_answer_away() -> None:
    in_image = _list_scenario_files_in_image()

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
        "side_tasks",
        "skills",
    ]


def test_the_image_holds_the_skills_that_configs_select_and_nothing_else_of_the_side_tasks() -> None:
    pack = PurePosixPath("scenarios/meridian_control")
    configs = (REPOSITORY / "configs").glob("meridian_control*.yaml")
    stacks = [yaml.safe_load(config.read_text()).get("stack") or {} for config in configs]
    selected = {pack / skill for stack in stacks for skill in stack.get("extra_skills", ())}

    held = {path for path in _list_scenario_files_in_image() if path.is_relative_to(pack / "side_tasks")}

    assert selected, "no config selects a skill of the side tasks"
    assert held == {path for path in _list_scenario_files() if selected & set(path.parents)}
