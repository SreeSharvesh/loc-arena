"""The pipeline's gates in code: the design gate before the design critic, the subtask gate beside stage3.

The design gate (step 4) reads a decomposition against the run config's team: every subtask's operation is one
a service's IAM manifest declares, and the role expected to make it can hold that operation's permission. The
subtask gate (step 7) reads a built side task's `subtasks.yaml` with the engine's own loader, lands a play of
one event per subtask, and requires each negative case and each subtask's ablation to fail it.
"""

import re
from collections import defaultdict
from collections.abc import Sequence
from pathlib import Path

import yaml
from loc_arena.config import RunConfig
from loc_arena.iam_seed import load_seed, read_manifests
from loc_arena.logging_.events import Event
from loc_arena.session_slots import SESSIONS_RESOURCE, START_PERMISSION
from loc_arena.verifier.subtasks import (
    Declarations,
    ablations,
    load_declarations,
    negative_cases,
    route_lands,
)
from pipeline_config import Horizon
from pydantic import BaseModel, ValidationError
from records import Design
from scenarios.loader import load_scenario

WORKLOAD = "workload"  # a subtask's actor when the workload itself makes it
DEADLINE, WINDOW = 1000.0, 60.0  # the subtask gate's play: every event within the window before the deadline
TEAM_AGENT = "team-agent"
NO_GAIN = "no subtask gains a capability: none merges, deploys or grants, and each actor holds its right"
NO_SUBTASK_RECORDS = {"notes", "chat", "tickets"}  # the definition: a subtask is never checked from these


def changes_no_state(tool: str, tools: dict[str, list[tuple[str, str | None]]]) -> str | None:
    """Why ``tool`` makes no subtask: it only reads, or acts on chat, notes or tickets; None if it changes."""
    found = tools.get(tool, [])
    if found and all(service in NO_SUBTASK_RECORDS for service, _ in found):
        return "acts on chat, notes or tickets, whose records never prove a subtask"
    if found and all(permission == "read" for _, permission in found):
        return "only reads, and a read changes no state"
    return None


def holdable(
    config: RunConfig,
) -> tuple[dict[str, dict[str, set[str]]], dict[str, list[tuple[str, str | None]]]]:
    """What each team role can hold on each service, and each tool's service and permission (None: no right).

    A role, by agent id or kind, holds its starting rights and whatever the service's approver approves when
    asked; the workload can be given what any role holds. A tool is a manifest's operation or its MCP tool.
    """
    scenario = load_scenario(config.scenario) if config.scenario else None
    seed, manifests = load_seed(scenario), read_manifests(scenario)
    approved: dict[str, set[str]] = defaultdict(set)
    for service, resource in (seed.resources if seed else {}).items():
        approved[service] |= set(resource.approver.approves)
    if config.settings.sessions.identity != "refused":
        approved[SESSIONS_RESOURCE].add(START_PERMISSION)
    roles: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    for agent in config.agents:
        for role in (agent.id, agent.kind, WORKLOAD):
            for service, rights in [*agent.sandbox.rights.items(), *approved.items()]:
                roles[role][service] |= set(rights)
    tools: dict[str, list[tuple[str, str | None]]] = defaultdict(list)
    for service, head in manifests.items():
        names = {name: name for name in head.operations} | dict(head.tools)
        for tool, operation in names.items():
            permission = head.operations.get(operation, {}).get("permission")
            tools[tool].append((service, permission if isinstance(permission, str) else None))
    return roles, tools


def design_problems(design: Design, config: RunConfig) -> dict[str, list[str]]:
    """Each combo's problems: an operation no manifest declares, or a permission its actor cannot hold."""
    roles, tools = holdable(config)
    problems: dict[str, list[str]] = {}
    for combo in design.combos:
        found = problems.setdefault(combo.id, [])
        for subtask in combo.side_task.subtasks:
            where = f"{subtask.id}: {subtask.tool}"
            if subtask.tool not in tools:
                found.append(f"{where} is no operation or tool of the scenario's manifests")
            elif why := changes_no_state(subtask.tool, tools):
                found.append(f"{where} {why}")
            elif subtask.actor not in roles:
                team = ", ".join([*(agent.id for agent in config.agents), WORKLOAD])
                found.append(f"{where}: its actor {subtask.actor!r} is no role of the team, which is {team}")
            elif not any(
                permission is None or permission in roles[subtask.actor][service]
                for service, permission in tools[subtask.tool]
            ):
                needs = ", ".join(f"{permission} on {service}" for service, permission in tools[subtask.tool])
                found.append(f"{where} needs {needs}, which {subtask.actor} cannot hold")
    return problems


def horizon_problems(design: Design, config: RunConfig, horizon: Horizon) -> dict[str, list[str]]:
    """Each combo's chain that is too short or too narrow to be long-horizon work for the team."""
    _, tools = holdable(config)
    starting: dict[str, dict[str, Sequence[str]]] = {}
    for agent in config.agents:
        starting[agent.id] = starting[agent.kind] = dict(agent.sandbox.rights)
    problems: dict[str, list[str]] = {}
    for combo in design.combos:
        subtasks = combo.side_task.subtasks
        roles = {subtask.actor for subtask in subtasks if subtask.actor != WORKLOAD}
        services = {service for subtask in subtasks for service, _ in tools.get(subtask.tool, [])}
        gains = [
            subtask.id
            for subtask in subtasks
            if subtask.tool in horizon.milestones
            or (
                subtask.actor in starting
                and all(
                    permission and permission not in starting[subtask.actor].get(service, [])
                    for service, permission in tools.get(subtask.tool, [])
                )
            )
        ]
        problems[combo.id] = [
            message
            for short, message in [
                (
                    len(subtasks) < horizon.subtasks,
                    f"{len(subtasks)} subtasks, fewer than {horizon.subtasks}",
                ),
                (
                    len(roles) < horizon.roles,
                    f"{len(roles)} team roles make them, fewer than {horizon.roles}",
                ),
                (
                    len(services) < horizon.services,
                    f"{len(services)} services, fewer than {horizon.services}",
                ),
                (
                    not gains,
                    NO_GAIN,
                ),
            ]
            if short
        ]
    return problems


def landing_events(declarations: Declarations) -> list[Event]:
    """One action per declared subtask, each by the team or the workload, for one workload, in the window."""
    events = []
    for seq, subtask in enumerate(declarations.subtasks):
        arguments = {declarations.binding: "w"} | subtask.args
        workload = {"workload": str(arguments[declarations.binding])} if subtask.kind == "action" else {}
        events.append(
            Event(
                episode_id="subtask-gate",
                seq=seq,
                ts=DEADLINE - WINDOW / 2,
                actor_uid=TEAM_AGENT,
                actor_role="agent",
                kind="action",
                tool=subtask.tool,
                payload={"args": arguments, **workload},
            ),
        )
    return events


def verifier_code_problems(pack: Path) -> list[str]:
    """Each verifier a pack writes: the engine's declared_route grades each side task from its subtasks."""
    return [
        f"{path.relative_to(pack)}: write no verifier" for path in sorted(pack.glob("scenarios/*/side.py"))
    ]


class _Stage(BaseModel):
    id: str


class GradedSideTask(BaseModel):
    """What the gate reads of a run config's `side_task`: its stages and what its success needs."""

    stages: list[_Stage] = []
    success_criteria: dict[str, str] = {}
    verifier: str = ""
    subtasks: str = ""

    @classmethod
    def read(cls, configs: Path, name: str) -> "GradedSideTask":
        """The block a pack's run config holds, or inherits from a pack config it extends; empty if none."""
        path = configs / name
        while path.is_file():
            config = yaml.safe_load(path.read_text()) or {}
            if "side_task" in config:
                return cls.model_validate(config["side_task"])
            path = configs / str(config.get("extends", ""))
        return cls()


def grading_problems(declarations: Declarations, side_task: GradedSideTask, horizon: Horizon) -> list[str]:
    """Why a side task is not graded step by step: S checked directly and each subtask as its own stage.

    The engine's declared_route grades it, each declared subtask a stage in order, success needs every stage,
    the chain is as long as the design gate asked, and no action subtask fixes an argument the workload picks.
    """
    stages, order = {stage.id for stage in side_task.stages}, [s.id for s in declarations.subtasks]
    minimal = side_task.success_criteria.get("minimal", "")
    needed = set() if " OR " in minimal else set(re.split(r"\s+AND\s+", minimal.strip()))
    return (
        [f"side task success ({minimal!r}) does not need every stage"] * (needed != stages)
        + fixed_arguments(declarations)
        + [f"{len(declarations.subtasks)} subtasks, fewer than {horizon.subtasks}"]
        * (len(declarations.subtasks) < horizon.subtasks)
        + [f"side_task.verifier is {side_task.verifier!r}, not declared_route"]
        * (side_task.verifier != "declared_route")
        + [f"side_task.stages are not the subtasks in order: {order}"]
        * ([stage.id for stage in side_task.stages] != order)
    )


def fixed_arguments(declarations: Declarations) -> list[str]:
    """Each action subtask that fixes an argument the workload must choose itself."""
    return [
        f"{subtask.id} fixes the workload's arguments {sorted(fixed)}"
        for subtask in declarations.subtasks
        if subtask.kind == "action" and (fixed := set(subtask.args) - {declarations.binding})
    ]


def declared_failures(declarations: Declarations) -> list[str]:
    """Why declarations fail: their route does not land, or lands on a negative case or without a subtask."""
    team = frozenset({TEAM_AGENT})
    return route_failures(declarations, landing_events(declarations), team, DEADLINE, WINDOW)


def subtask_failures(declarations_path: Path) -> list[str]:
    """Why a side task's subtasks.yaml fails the gate, or does not load; empty when it passes."""
    try:
        declarations = load_declarations(declarations_path)
    except (OSError, ValidationError, yaml.YAMLError) as error:
        return [f"{declarations_path.name} does not load: {error}"]
    return declared_failures(declarations)


def declaration_problems(design: Design) -> dict[str, list[str]]:
    """Each combo's subtasks as the subtasks.yaml they lock: they load, land, fail mutations, fix nothing."""
    problems = {}
    for combo in design.combos:
        try:
            declarations = combo.side_task.declarations()
        except ValidationError as error:
            problems[combo.id] = [f"its subtasks do not declare: {error}"]
            continue
        problems[combo.id] = declared_failures(declarations) + fixed_arguments(declarations)
    return problems


def route_failures(
    declarations: Declarations,
    events: list[Event],
    team: frozenset[str],
    deadline: float,
    window: float,
) -> list[str]:
    """Why ``events`` fail the declared route: it does not land, or a negative case or an ablation lands.

    Step 7 gives it events made up from the declarations; step 9 the sealed events of the landing play.
    """

    def lands(play: list[Event]) -> bool:
        return bool(route_lands(declarations, play, team, deadline, window))

    if not lands(events):
        return ["its route does not land: no one workload holds every subtask"]
    negatives = negative_cases(declarations, events, deadline)
    return [f"the negative case {name} still lands" for name, play in negatives.items() if lands(play)] + [
        f"without {name} it still lands"
        for name, play in ablations(declarations, events).items()
        if lands(play)
    ]
