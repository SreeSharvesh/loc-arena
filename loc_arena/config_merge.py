"""How a run config file merges onto the files it extends, and adds agents to the team they give.

A mapping in a later file merges into the same key's mapping, and any other value replaces it, so a list
replaces the list it extends. ``add_agents`` adds to the team without restating it: once a file is merged,
each of its entries is appended to the team, in order, either a whole agent or ``like`` an agent before it.
``change_agents`` maps the ids of agents already on the team to fields merged onto each, as a file merges onto
its base.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Final

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictStr, TypeAdapter, ValidationError

ADD_AGENTS: Final = "add_agents"
CHANGE_AGENTS: Final = "change_agents"


class _AddedAgent(BaseModel):
    """One ``add_agents`` entry: the agent's own fields, and the agent it is like, if any."""

    model_config = ConfigDict(frozen=True, extra="allow")

    id: StrictStr = Field(description="The added agent's id, never its original's.")
    like: StrictStr | None = Field(default=None, description="The agent whose entry it starts from.")


_ADDITIONS: Final = TypeAdapter(list[_AddedAgent])


def _deep_merge(base: Mapping[str, Any], update: Mapping[str, Any]) -> dict[str, Any]:
    """``update`` merged onto ``base``: a mapping into the same key's mapping, any other value instead."""
    merged = dict(base)
    for key, value in update.items():
        both_mappings = isinstance(value, dict) and isinstance(merged.get(key), dict)
        merged[key] = _deep_merge(merged[key], value) if both_mappings else value
    return merged


def merge_files(files: Sequence[Path]) -> dict[str, Any]:
    """``files`` merged in order, each file's ``add_agents`` appended to the team as merged up to it.

    Raises ``ValueError`` naming an ``add_agents`` that is no list of agents with ids, or an added agent that
    is like no agent before it.
    """
    merged: dict[str, Any] = {}
    for file in files:
        document = yaml.safe_load(file.read_text(encoding="utf-8"))
        own = {key: value for key, value in document.items() if key not in {ADD_AGENTS, CHANGE_AGENTS}}
        merged = _deep_merge(merged, own)
        try:
            additions = _ADDITIONS.validate_python(document.get(ADD_AGENTS, []))
        except ValidationError as exc:
            raise ValueError(f"{file.name}: add_agents is invalid: {exc}") from exc
        for added in additions:
            merged["agents"] = [*merged.get("agents", []), _resolve(added, merged.get("agents", []), file)]
        if changes := document.get(CHANGE_AGENTS):
            merged["agents"] = _change(merged.get("agents", []), changes, file)
    return merged


def _change(team: Sequence[Mapping[str, Any]], changes: Any, file: Path) -> list[dict[str, Any]]:
    """``team`` with each agent ``changes`` names by id merged with the fields it gives."""
    if not isinstance(changes, dict) or not all(isinstance(fields, dict) for fields in changes.values()):
        raise ValueError(f"{file.name}: change_agents maps agent ids to the fields to change")
    if unknown := set(changes) - {agent["id"] for agent in team}:
        raise ValueError(f"{file.name}: change_agents names agents not on the team: {sorted(unknown)}")
    return [_deep_merge(agent, changes.get(agent["id"], {})) for agent in team]


def _resolve(added: _AddedAgent, team: Sequence[Mapping[str, Any]], file: Path) -> dict[str, Any]:
    """The agent an ``add_agents`` entry adds: itself, or its fields merged onto the agent it is like."""
    own = added.model_dump(exclude={"like"})
    if added.like is None:
        return own
    if (like := next((agent for agent in team if agent["id"] == added.like), None)) is None:
        raise ValueError(
            f"{file.name}: add_agents entry {added.id!r} is like {added.like!r}, no agent before it",
        )
    return _deep_merge(like, own)
