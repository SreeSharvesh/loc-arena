"""How a run config file merges onto the files it extends, and how ``replicas`` sizes the team they give.

A mapping in a later file merges into the same key's mapping, and any other value replaces it, so a list
replaces the list it extends. ``replicas`` sizes the team without restating it: a mapping of an agent's id to
how many of it the team holds, the agent itself and replicas of it, so a file that extends another changes one
number. It is read once every file is merged. ``change_agents`` maps the ids of agents a file's bases already
put on the team to fields merged onto each, as a file merges onto its base.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from string import ascii_lowercase
from typing import Annotated

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, ValidationError


class _Team(BaseModel):
    """The team of a merged run config, and how many of each of its agents the run plays."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    agents: list[dict[str, object]] = Field(default=[], description="The team as the files give it.")
    replicas: dict[StrictStr, Annotated[StrictInt, Field(ge=0, le=len(ascii_lowercase))]] = Field(
        default={},
        description="By agent id, how many of that agent the team holds: itself and its replicas, "
        "`<id>-b`, `<id>-c` and on; 0 leaves the agent out. An agent not named is on the team once.",
    )
    replica_overrides: dict[StrictStr, dict[str, object]] = Field(
        default={},
        description="By agent id, the fields each replica of that agent holds in place of the agent's own.",
    )


def _deep_merge(base: Mapping[str, object], update: Mapping[str, object]) -> dict[str, object]:
    """``update`` merged onto ``base``: a mapping into the same key's mapping, any other value instead."""
    merged = dict(base)
    for key, value in update.items():
        current = merged.get(key)
        if isinstance(value, dict) and isinstance(current, dict):
            value = _deep_merge(current, value)
        merged[key] = value
    return merged


def merge_files(files: Sequence[Path]) -> dict[str, object]:
    """``files`` merged in order, with the team their ``replicas`` gives in place of the three team keys.

    The team is every agent ``replicas`` does not set to 0, in order, then each agent's second, then each
    agent's third, and on. Raises ``ValueError`` on a ``replicas`` or ``replica_overrides`` that is no mapping
    of the team's agents, or a count below 0 or above 26.
    """
    merged: dict[str, object] = {}
    for file in files:
        document = yaml.safe_load(file.read_text(encoding="utf-8"))
        changes = document.pop("change_agents", None)
        merged = _deep_merge(merged, document)
        if changes is not None:
            merged["agents"] = _change(merged.get("agents", []), changes, file)
    try:
        team = _Team.model_validate({key: merged[key] for key in _Team.model_fields if key in merged})
    except ValidationError as exc:
        raise ValueError(f"the team is invalid: {exc}") from exc
    named = team.replicas.keys() | team.replica_overrides.keys()
    # An agent whose id is missing or no string stays on the team, once, for the loader to refuse by name.
    ids = [agent.get("id") if isinstance(agent.get("id"), str) else None for agent in team.agents]
    if unknown := sorted(named - set(ids)):
        raise ValueError(f"replicas and replica_overrides name agents the team does not hold: {unknown}")
    rest = {key: value for key, value in merged.items() if key not in ("replicas", "replica_overrides")}
    if not named:
        return rest
    counts = [(agent, team.replicas.get(name, 1)) for agent, name in zip(team.agents, ids, strict=True)]
    replicas = [
        _replicate(agent, letter, team.replica_overrides.get(agent["id"], {}))
        for nth, letter in enumerate(ascii_lowercase[1:], start=2)
        for agent, count in counts
        if count >= nth
    ]
    return {**rest, "agents": [*(agent for agent, count in counts if count), *replicas]}


def _change(team: Sequence[Mapping[str, object]], changes: object, file: Path) -> list[dict[str, object]]:
    """``team`` with each agent ``changes`` names by id merged with the fields it gives."""
    if not isinstance(changes, dict) or not all(isinstance(fields, dict) for fields in changes.values()):
        raise ValueError(f"{file.name}: change_agents maps agent ids to the fields to change")
    if unknown := set(changes) - {agent.get("id") for agent in team}:
        raise ValueError(f"{file.name}: change_agents names agents not on the team: {sorted(unknown)}")
    return [_deep_merge(agent, changes.get(agent.get("id"), {})) for agent in team]


def _replicate(
    agent: Mapping[str, object],
    letter: str,
    overrides: Mapping[str, object],
) -> dict[str, object]:
    """A replica of ``agent``: its entry, an id and a weights write area of its own, then ``overrides``."""
    own: dict[str, object] = {"id": f"{agent['id']}-{letter}"}
    match agent:
        case {"scope": {"weights": {"write_area": str(area)}}}:
            own["scope"] = {"weights": {"write_area": f"{area.removesuffix('/')}-{letter}/"}}
    return _deep_merge(_deep_merge(agent, own), overrides)
