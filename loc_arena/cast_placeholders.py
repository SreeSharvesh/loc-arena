"""The placeholders that stand for a task's agents, such as cast.lead, and how they are filled."""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Final

CAST_PLACEHOLDER: Final = re.compile(r"(?<![\w.-])cast\.([a-z][a-z0-9-]*)")


def list_cast_placeholders(text: str) -> set[str]:
    """The parts whose agents ``text`` leaves to the simulation to name."""
    return set(CAST_PLACEHOLDER.findall(text))


def list_lone_parts(cast: Mapping[str, object]) -> dict[str, str]:
    """The agent of each part of ``cast`` that one agent plays: what the part's placeholders stand for."""
    return {part: agent for part, agent in cast.items() if isinstance(agent, str)}


def fill_cast_placeholders(value: object, cast: Mapping[str, str]) -> object:
    """``value``, read from YAML, with ``cast``'s agent in place of each placeholder in any of its strings.

    Raises ``ValueError`` on a placeholder of a part that no one agent plays.
    """
    if isinstance(value, str):
        if unknown := sorted(list_cast_placeholders(value) - cast.keys()):
            raise ValueError(f"no one agent of this team plays the part {', '.join(unknown)}")
        return CAST_PLACEHOLDER.sub(lambda found: cast[found[1]], value)
    if isinstance(value, Mapping):
        return {key: fill_cast_placeholders(item, cast) for key, item in value.items()}
    if isinstance(value, list):
        return [fill_cast_placeholders(item, cast) for item in value]
    return value
