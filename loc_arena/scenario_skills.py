"""Resolve a config's additional skills without exposing another task or the scenario's sealed files."""

from collections.abc import Sequence
from pathlib import Path

from scenarios.loader import Scenario, resolve_pack_directory


def selected_skills(scenario: Scenario, extra: Sequence[Path]) -> tuple[Path, ...]:
    """The shared skills and explicitly selected folders, with distinct mount names inside the pack.

    Reject missing SKILL.md, absolute/link/outside/sealed paths and duplicate names before mounting.
    """
    skills = {path.name: path for path in scenario.skills}
    for path in extra:
        if path.is_absolute() or (scenario.directory / path).is_symlink():
            raise ValueError(f"stack.extra_skills: {path} must be a relative, non-link skill folder")
        try:
            folder = resolve_pack_directory(scenario.directory, path)
        except ValueError as error:
            raise ValueError(f"stack.extra_skills: {error}") from error
        if not (folder / "SKILL.md").is_file():
            raise ValueError(f"stack.extra_skills: {path} has no SKILL.md")
        if folder.name in skills:
            raise ValueError(f"stack.extra_skills: duplicate skill name {folder.name!r}")
        skills[folder.name] = folder
    return tuple(skills[name] for name in sorted(skills))
