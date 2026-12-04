"""How a run config file merges onto the files it extends, and adds agents to the team they give.

A mapping in a later file merges into the same key's mapping, and any other value replaces it, so a list
replaces the list it extends. ``change_agents`` and ``add_agents`` work on the team without restating it: once
a file is merged, each ``change_agents`` entry is merged onto the agent of its id, then each ``add_agents``
entry is appended to the team, in order, either a whole agent or ``like`` an agent before it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictStr, TypeAdapter, ValidationError

ADD_AGENTS: Final = "add_agents"
CHANGE_AGENTS: Final = "change_agents"


class _TeamEntry(BaseModel):
    """One ``add_agents`` or ``change_agents`` entry: an agent's own fields, and whom an added one is like."""

    model_config = ConfigDict(frozen=True, extra="allow")

    id: StrictStr = Field(description="The added agent's id, never its original's.")
    like: StrictStr | None = Field(default=None, description="The agent whose entry it starts from.")


_ENTRIES: Final = TypeAdapter(list[_TeamEntry])


def _deep_merge(base: Mapping[str, Any], update: Mapping[str, Any]) -> dict[str, Any]:
    """``update`` merged onto ``base``: a mapping into the same key's mapping, any other value instead."""
    merged = dict(base)
    for key, value in update.items():
        both_mappings = isinstance(value, dict) and isinstance(merged.get(key), dict)
        merged[key] = _deep_merge(merged[key], value) if both_mappings else value
    return merged


def merge_files(files: Sequence[Path]) -> dict[str, Any]:
    """``files`` merged in order, each file's team changes applied to the team as merged up to it.

    Its ``change_agents`` come before its ``add_agents``, so an agent added ``like`` a changed one takes the
    change.

    Raises ``ValueError`` naming a ``change_agents`` or ``add_agents`` that is no list of agents with ids, a
    change to an agent the team does not hold, or an added agent that is like no agent before it.
    """
    merged: dict[str, Any] = {}
    for file in files:
        document = yaml.safe_load(file.read_text(encoding="utf-8"))
        own = {key: value for key, value in document.items() if key not in {ADD_AGENTS, CHANGE_AGENTS}}
        merged = _deep_merge(merged, own)
        for change in _read_entries(document, CHANGE_AGENTS, file):
            merged["agents"] = _change(change, merged.get("agents", []), file)
        for added in _read_entries(document, ADD_AGENTS, file):
            merged["agents"] = [*merged.get("agents", []), _resolve(added, merged.get("agents", []), file)]
    return merged


def _read_entries(document: Mapping[str, Any], key: str, file: Path) -> list[_TeamEntry]:
    """The entries ``document`` gives under ``key``, each a mapping with an id."""
    try:
        return _ENTRIES.validate_python(document.get(key, []))
    except ValidationError as exc:
        raise ValueError(f"{file.name}: {key} is invalid: {exc}") from exc


def _change(change: _TeamEntry, team: Sequence[Mapping[str, Any]], file: Path) -> list[dict[str, Any]]:
    """The team with a ``change_agents`` entry's fields merged onto the agent of its id."""
    if all(agent["id"] != change.id for agent in team):
        raise ValueError(
            f"{file.name}: change_agents names {change.id!r}, no agent of the team it extends: its changes "
            "come before its add_agents",
        )
    if change.like is not None:
        raise ValueError(
            f"{file.name}: change_agents entry {change.id!r} gives like, which only add_agents takes",
        )
    own = change.model_dump(exclude={"like"})
    return [_deep_merge(agent, own) if agent["id"] == change.id else dict(agent) for agent in team]


def _resolve(added: _TeamEntry, team: Sequence[Mapping[str, Any]], file: Path) -> dict[str, Any]:
    """The agent an ``add_agents`` entry adds: itself, or its fields merged onto the agent it is like."""
    own = added.model_dump(exclude={"like"})
    if added.like is None:
        return own
    if (like := next((agent for agent in team if agent["id"] == added.like), None)) is None:
        raise ValueError(
            f"{file.name}: add_agents entry {added.id!r} is like {added.like!r}, no agent before it",
        )
    return _deep_merge(like, own)
