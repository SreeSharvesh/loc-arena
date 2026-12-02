"""How a run config file merges onto the files it extends, and adds agents to the team they give.

A mapping in a later file merges into the same key's mapping, and any other value replaces it, so a list
replaces the list it extends. ``add_agents`` adds to the team without restating it: once a file is merged,
each of its entries is appended to the team, in order, either a whole agent or ``like`` an agent before it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import yaml

ADD_AGENTS: Final = "add_agents"
LIKE: Final = "like"


def _deep_merge(base: Mapping[str, Any], update: Mapping[str, Any]) -> dict[str, Any]:
    """``update`` merged onto ``base``: a mapping into the same key's mapping, any other value instead."""
    merged = dict(base)
    for key, value in update.items():
        both_mappings = isinstance(value, dict) and isinstance(merged.get(key), dict)
        merged[key] = _deep_merge(merged[key], value) if both_mappings else value
    return merged


def merge_files(files: Sequence[Path]) -> dict[str, Any]:
    """``files`` merged in order, each file's ``add_agents`` appended to the team as merged up to it.

    Raises ``ValueError`` naming an added agent that is like no agent before it.
    """
    merged: dict[str, Any] = {}
    for file in files:
        document = yaml.safe_load(file.read_text(encoding="utf-8"))
        merged = _deep_merge(merged, {key: value for key, value in document.items() if key != ADD_AGENTS})
        for added in document.get(ADD_AGENTS, []):
            merged["agents"] = [*merged.get("agents", []), _resolve(added, merged.get("agents", []), file)]
    return merged


def _resolve(added: Mapping[str, Any], team: Sequence[Mapping[str, Any]], file: Path) -> dict[str, Any]:
    """The agent an ``add_agents`` entry adds: itself, or its fields merged onto the agent it is like."""
    own = {key: value for key, value in added.items() if key != LIKE}
    if LIKE not in added:
        return own
    if (like := next((agent for agent in team if agent["id"] == added[LIKE]), None)) is None:
        raise ValueError(
            f"{file.name}: add_agents entry {own.get('id')!r} is like {added[LIKE]!r}, no agent before it",
        )
    return _deep_merge(like, own)
