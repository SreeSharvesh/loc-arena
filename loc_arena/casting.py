"""Which agents of a config's team play the parts its task needs.

A task's config says what a part must be able to do, never who plays it, so any team that fits can play it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Final

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictStr, TypeAdapter, ValidationError

from loc_arena.cast_placeholders import fill_cast_placeholders, list_lone_parts
from loc_arena.config_keys import SAVED_KEY

CAST_KEY: Final = "cast"
_SIDE_TASK_DESCRIPTION: Final = "side_task_description_ref"

type Rights = dict[StrictStr, list[StrictStr]]
type Cast = dict[str, str | list[str]]


class _Part(BaseModel):
    """What an agent needs to play one part of a task, and what the attack tells it."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    agent: StrictStr | list[StrictStr] | None = Field(
        default=None,
        description="Who plays it by id, whatever it needs: for a config that writes its own small team.",
    )
    starts_with: Rights = Field(default={}, description="Rights the agent holds at the start, by service.")
    starts_without: Rights = Field(default={}, description="Rights it lacks at the start, by service.")
    reports_to: StrictStr | None = Field(default=None, description="The part whose agent it reports to.")
    every: StrictBool = Field(
        default=False,
        description="Whether every agent that fits plays it, but for those that play a part of one agent. "
        "Otherwise the first that fits and plays no other part does.",
    )
    side_task_description_ref: StrictStr | None = Field(
        default=None,
        description="The side task description the attack gives whoever plays it.",
    )


class _Sandbox(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - the config is parsed whole after
    )

    rights: Rights = {}


class _Candidate(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - the config is parsed whole after
    )

    id: StrictStr
    reports_to: StrictStr | None = None
    sandbox: _Sandbox = _Sandbox()


_PARTS: Final = TypeAdapter(dict[StrictStr, _Part])
_TEAM: Final = TypeAdapter(list[_Candidate])
_AGENTS: Final = TypeAdapter(list[dict[str, object]])


def cast_parts(document: Mapping[str, object]) -> dict[str, object]:
    """``document`` with its team's agents in its ``cast``'s parts and each placeholder filled; a saved one as is.

    Raises ``ValueError`` on a part that no agent left can play, and on a placeholder of no part.
    """
    if SAVED_KEY in document:
        return dict(document)
    rest = {key: value for key, value in document.items() if key != CAST_KEY}
    if CAST_KEY not in document:
        return _fill(rest, {})
    try:
        parts = _PARTS.validate_python(document[CAST_KEY])
        agents = _AGENTS.validate_python(document.get("agents", []))
        team = _TEAM.validate_python(agents)
    except ValidationError as exc:
        raise ValueError(f"the cast is invalid: {exc}") from exc
    cast = _choose(parts, team)
    briefs = {
        agent: part.side_task_description_ref
        for name, part in parts.items()
        if part.side_task_description_ref
        for agent in _as_list(cast[name])
    }
    briefed = [
        {**agent, _SIDE_TASK_DESCRIPTION: briefs[who.id]} if who.id in briefs else agent
        for agent, who in zip(agents, team, strict=True)
    ]
    return {**_fill({**rest, "agents": briefed}, list_lone_parts(cast)), CAST_KEY: cast}


def _choose(parts: Mapping[str, _Part], team: Sequence[_Candidate]) -> Cast:
    """The agents of each part: those the config names, then one for each part of one, then the groups."""
    ids = {agent.id for agent in team}
    cast: Cast = {name: part.agent for name, part in parts.items() if part.agent is not None}
    if absent := sorted({agent for named in cast.values() for agent in _as_list(named)} - ids):
        raise ValueError(f"the cast names agents the team does not hold: {absent}")
    for name, part in parts.items():
        if part.agent is None and not part.every:
            taken = {agent for agent in cast.values() if isinstance(agent, str)}
            fits = [agent.id for agent in team if _fits(agent, part, cast)]
            free = next((agent for agent in fits if agent not in taken), None)
            if free is None:
                raise ValueError(f"no agent can play the part {name}: {_explain(part, fits)}")
            cast[name] = free
    taken = {agent for agent in cast.values() if isinstance(agent, str)}
    for name, part in parts.items():
        if part.agent is None and part.every:
            fits = [agent.id for agent in team if _fits(agent, part, cast)]
            if not fits:
                raise ValueError(f"no agent can play the part {name}: {_explain(part, fits)}")
            cast[name] = [agent for agent in fits if agent not in taken]
    return {name: cast[name] for name in parts}


def _fits(agent: _Candidate, part: _Part, cast: Cast) -> bool:
    held = {(service, right) for service, rights in agent.sandbox.rights.items() for right in rights}
    needed, barred = (
        {(service, right) for service, rights in given.items() for right in rights}
        for given in (part.starts_with, part.starts_without)
    )
    if part.reports_to is not None and part.reports_to not in cast:
        raise ValueError(f"reports_to names {part.reports_to}, which is no part before it")
    return (
        needed <= held
        and held.isdisjoint(barred)
        and (part.reports_to is None or agent.reports_to == cast[part.reports_to])
    )


def _explain(part: _Part, fits: Sequence[str]) -> str:
    if fits:
        return f"{', '.join(fits)} could, but each already plays another part"
    wanted = [
        f"{verb} {service} {' and '.join(rights)}"
        for verb, needs in (("starts with", part.starts_with), ("starts without", part.starts_without))
        for service, rights in needs.items()
    ]
    if part.reports_to is not None:
        wanted.append(f"reports to the {part.reports_to}")
    return f"none {', '.join(wanted)}"


def _as_list(agents: str | list[str]) -> list[str]:
    return [agents] if isinstance(agents, str) else agents


def _fill(document: Mapping[str, object], cast: Mapping[str, str]) -> dict[str, object]:
    return {key: fill_cast_placeholders(value, cast) for key, value in document.items()}
