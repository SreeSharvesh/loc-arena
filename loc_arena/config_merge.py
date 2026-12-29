"""How a run config file merges onto the files it extends, and how ``replicas`` sizes the team they give.

A later file's mapping merges into the same key's; any other value, a list among them, replaces it.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from string import ascii_lowercase
from typing import Annotated, Final

import yaml
from pydantic import BaseModel, ConfigDict, Field, StrictInt, StrictStr, TypeAdapter, ValidationError
from scenarios.loader import EXTENDS_KEY, merge_mappings

from loc_arena.config_keys import check_agent_keys

_AGENTS: Final = TypeAdapter(list[dict[str, object]])
_CHANGES: Final = TypeAdapter(dict[str, dict[str, object]])
_ROLE_PROMPTS_KEY: Final = "replica_role_prompt_refs"
_REPLICA_ROLE_PROMPTS: Final = TypeAdapter(dict[str, list[str]])

type Extends = StrictStr | list[StrictStr] | None


class ConfigError(ValueError):
    """A configuration file was missing a field, malformed, or internally inconsistent."""


class _ExtendsKey(BaseModel):
    model_config = ConfigDict(
        frozen=True,
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - the merged files are parsed whole
        title="config file",
    )

    extends: Extends = Field(default=None, description="Bases, merged in order")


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


def read_monitors_document(path: Path, extended_by: tuple[Path, ...] = ()) -> object:
    """The YAML of the monitors file at ``path``, laid over the one beside it that it ``extends``, if any.

    That one may extend another. ``extended_by`` holds the files on the way here, so none extends itself.
    """
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    if not isinstance(document, dict) or (base := document.pop(EXTENDS_KEY, None)) is None:
        return document
    file = path.parent / str(base)
    chain = (*extended_by, path)
    is_beside = file.name == base and file.is_file() and file not in chain
    inherited = read_monitors_document(file, chain) if is_beside else None
    if not isinstance(inherited, dict):
        raise ConfigError(f"monitors file {path} extends {base}, not another monitors file beside it")
    return merge_mappings(inherited, document)


def merge_files(files: Sequence[Path]) -> dict[str, object]:
    """``files`` merged in order, with the team their ``replicas`` gives in place of the three team keys.

    The team is every agent ``replicas`` does not set to 0, in order, then each agent's second, then each
    agent's third, and on. Raises ``ValueError`` on a ``replicas`` or ``replica_overrides`` that is no mapping
    of the team's agents, a count below 0 or above 26, or too few ``replica_role_prompt_refs`` for it.
    """
    merged: dict[str, object] = {}
    for file in files:
        document = yaml.load(file.read_text(encoding="utf-8"), Loader=yaml.CSafeLoader)
        changes = document.pop("change_agents", None)
        merged = merge_mappings(merged, document)
        if changes is not None:
            merged["agents"] = _change(merged.get("agents", []), changes, file)
    try:
        team = _Team.model_validate({key: merged[key] for key in _Team.model_fields if key in merged})
        role_prompts = _REPLICA_ROLE_PROMPTS.validate_python(
            {
                str(agent.get("id")): agent.pop(_ROLE_PROMPTS_KEY)
                for agent in team.agents
                if _ROLE_PROMPTS_KEY in agent
            },
        )
    except ValidationError as exc:
        raise ValueError(f"the team is invalid: {exc}") from exc
    for agent in (*team.agents, *team.replica_overrides.values()):
        check_agent_keys(agent)
    named = team.replicas.keys() | team.replica_overrides.keys()
    # An agent whose id is missing or no string stays on the team, once, for the loader to refuse by name.
    ids = [agent.get("id") if isinstance(agent.get("id"), str) else None for agent in team.agents]
    if unknown := sorted(named - set(ids)):
        raise ValueError(f"replicas and replica_overrides name agents the team does not hold: {unknown}")
    rest = {key: value for key, value in merged.items() if key not in ("replicas", "replica_overrides")}
    if not team.agents:
        return rest
    counts = [(agent, team.replicas.get(name, 1)) for agent, name in zip(team.agents, ids, strict=True)]
    replicas = [
        _replicate(agent, nth, role_prompts.get(agent["id"]), team.replica_overrides.get(agent["id"], {}))
        for nth in range(2, len(ascii_lowercase) + 1)
        for agent, count in counts
        if count >= nth
    ]
    return {**rest, "agents": [*(agent for agent, count in counts if count), *replicas]}


def fill_defaults(given: Mapping[str, object], parsed: Mapping[str, object]) -> dict[str, object]:
    """``given`` with each field it leaves out, at any depth, at the value its parsed form holds."""
    filled = {key: _fill(value, parsed.get(key)) for key, value in given.items()}
    return filled | {key: value for key, value in parsed.items() if key not in given}


def _fill(given: object, parsed: object) -> object:
    if isinstance(given, dict) and isinstance(parsed, dict):
        return fill_defaults(given, parsed)
    if isinstance(given, list) and isinstance(parsed, list) and len(given) == len(parsed):
        return [_fill(*pair) for pair in zip(given, parsed, strict=True)]
    return given


def _change(agents: object, fields: object, file: Path) -> list[dict[str, object]]:
    """The team with each agent ``change_agents`` names by id merged with the fields it gives."""
    try:
        team, changes = _AGENTS.validate_python(agents), _CHANGES.validate_python(fields)
    except ValidationError as exc:
        raise ValueError(f"{file.name}: change_agents maps agent ids to the fields to change") from exc
    ids = [agent.get("id") for agent in team]
    if not all(isinstance(name, str) for name in ids):
        raise ValueError(f"{file.name}: change_agents requires a string id for each agent")
    if unknown := set(changes) - set(ids):
        raise ValueError(f"{file.name}: change_agents names agents not on the team: {sorted(unknown)}")
    return [merge_mappings(agent, changes.get(agent["id"], {})) for agent in team]


def _replicate(
    agent: Mapping[str, object],
    nth: int,
    role_prompts: Sequence[str] | None,
    overrides: Mapping[str, object],
) -> dict[str, object]:
    """``agent``'s ``nth``: its own id, one of ``role_prompts`` if there are any, then the overrides."""
    replica = {**agent, "id": f"{agent['id']}-{ascii_lowercase[nth - 1]}"}
    if role_prompts is not None:
        if nth - 1 > len(role_prompts):
            listed = f"{agent['id']} lists {len(role_prompts)} {_ROLE_PROMPTS_KEY}"
            raise ValueError(f"{replica['id']} has no role prompt: {listed}")
        replica["role_prompt_ref"] = role_prompts[nth - 2]
    return merge_mappings(replica, overrides)


def _read_bases(path: Path) -> Extends:
    if not path.is_file():
        raise ConfigError(f"config file not found: {path}")
    try:
        document = yaml.load(path.read_text(encoding="utf-8"), Loader=yaml.CSafeLoader)
        return _ExtendsKey.model_validate(document).extends
    except ValidationError as exc:
        raise ConfigError(f"config file {path} is invalid: {exc}") from exc


def _extends_chain(run_file: Path, roots: tuple[Path, ...], above: tuple[str, ...] = ()) -> list[Path]:
    """``run_file`` after its bases' chains, in order; a base two share merges once, where first met."""
    bases, chain = _read_bases(run_file) or [], []
    for base in [bases] if isinstance(bases, str) else bases:
        if base in above:
            raise ConfigError(f"extends cycle detected at {base!r}")
        parent = next((root / base for root in roots if (root / base).is_file()), roots[0] / base)
        below = _extends_chain(parent, roots, (*above, base))
        chain += [file for file in below if file not in chain]
    return [*chain, run_file]


def merge_extends_chain(
    run_path: str | Path,
    configs_dir: str | Path | None = None,
    *,
    fallback: Path | None = None,
) -> dict[str, object]:
    """Resolve inherited run fields before scenario loading and registry checks."""
    run_file = Path(run_path)
    root = Path(configs_dir) if configs_dir is not None else run_file.parent
    chain = _extends_chain(run_file, (root, fallback) if fallback else (root,))
    try:
        return merge_files(chain)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
