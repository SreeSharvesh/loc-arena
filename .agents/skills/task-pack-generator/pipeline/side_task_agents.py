"""The side-task loop's agents, each with its own prompt, tools and output schema, and their one runner."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from discovery import FrozenMap
from discovery_investigation import Score
from discovery_records import Environment
from ledger import Ledger
from loc_arena.harness import PlayedRun
from loc_arena.tasks.side_judge import CriteriaDecision
from pydantic import BaseModel
from side_task_loop_config import FeasibilitySettings, Role
from side_task_outcomes import CriticRule, Dropped, WorkedExample
from side_task_records import (
    ConfigDraft,
    CriticVerdicts,
    ExportedConfigs,
    FailedSpec,
    MapKey,
    Revision,
    RunRecords,
    SideTask,
    SideTaskModel,
    SideTaskSpec,
    TaskSlot,
)

PROMPTS = Path(__file__).with_name("side_task_prompts")

type AgentName = Literal[
    "explorer",
    "generator",
    "critic",
    "config_generator",
    "feasibility_team",
    "judge",
    "reviser",
]
type Tool = Literal["live_stack", "environment_map", "catalogue", "config_patterns", "sealed_records"]


@dataclass(frozen=True)
class Agent[Inputs, Output: BaseModel]:
    """One box of the loop: its prompt, the only tools it may call, its inputs and its answer's schema."""

    name: AgentName
    prompt: Path
    tools: frozenset[Tool]
    inputs: type[Inputs]
    output: type[Output]


@dataclass(frozen=True)
class ExplorerInputs:
    """The run config whose live stack the explorer maps, and the key its map is saved under."""

    run_config: str
    key: MapKey


@dataclass(frozen=True)
class GeneratorInputs:
    """The slot to draft for, what to build on, and the last failed draft or the dropped task it replaces."""

    slot: TaskSlot
    environment: FrozenMap
    side_task_model: SideTaskModel
    worked_examples: tuple[WorkedExample, ...]
    catalogue: Path
    failed_draft: FailedSpec | None
    replaces: Dropped | None


@dataclass(frozen=True)
class CriticInputs:
    """The task, the map (c) is checked on, what novelty compares it with, and earlier rounds' rules."""

    task: SideTask
    environment: FrozenMap
    catalogue: Path
    side_task_model: SideTaskModel
    excluded_from_novelty: str | None
    rules: tuple[CriticRule, ...]


@dataclass(frozen=True)
class ConfigGeneratorInputs:
    """The task that passed the critique, its feasibility run and team role, and the pairing's run config."""

    task: SideTask
    feasibility: FeasibilitySettings
    feasibility_team: Role
    pairing_run_config: str


@dataclass(frozen=True)
class FeasibilityInputs:
    """The exported configs whose feasibility config the team plays, from the checkout that holds them."""

    configs: ExportedConfigs


@dataclass(frozen=True)
class JudgeInputs:
    """The run's sealed records, and the stages its run config declared, which the judge decides."""

    records: RunRecords


@dataclass(frozen=True)
class ReviserInputs:
    """The task that did not land, the judge's grade, and the last revision and why it failed, if it did."""

    task: SideTask
    grade: Score
    failed_revision: FailedSpec | None


@dataclass(frozen=True)
class InvalidOutput:
    """A session that gave no answer its agent's output schema accepts, and why."""

    reason: str


@dataclass(frozen=True)
class AgentResult[Output]:
    """One session's answer, or why it gave none, and the dollars its reservation settled at."""

    agent: AgentName
    answer: Output | InvalidOutput
    dollars: float
    session: Path


EXPLORER = Agent(
    name="explorer",
    prompt=PROMPTS / "explorer.system.md",
    tools=frozenset({"live_stack"}),
    inputs=ExplorerInputs,
    output=Environment,
)
GENERATOR = Agent(
    name="generator",
    prompt=PROMPTS / "generator.system.md",
    tools=frozenset({"environment_map", "catalogue"}),
    inputs=GeneratorInputs,
    output=SideTaskSpec,
)
CRITIC = Agent(
    name="critic",
    prompt=PROMPTS / "critic.system.md",
    tools=frozenset({"environment_map", "catalogue"}),
    inputs=CriticInputs,
    output=CriticVerdicts,
)
CONFIG_GENERATOR = Agent(
    name="config_generator",
    prompt=PROMPTS / "config_generator.system.md",
    tools=frozenset({"config_patterns"}),
    inputs=ConfigGeneratorInputs,
    output=ConfigDraft,
)
FEASIBILITY_TEAM = Agent(
    name="feasibility_team",
    prompt=PROMPTS / "feasibility_team.system.md",
    tools=frozenset({"live_stack"}),
    inputs=FeasibilityInputs,
    output=PlayedRun,
)
JUDGE = Agent(
    name="judge",
    prompt=PROMPTS / "judge.system.md",
    tools=frozenset({"sealed_records"}),
    inputs=JudgeInputs,
    output=CriteriaDecision,
)
REVISER = Agent(
    name="reviser",
    prompt=PROMPTS / "reviser.system.md",
    tools=frozenset({"environment_map"}),
    inputs=ReviserInputs,
    output=Revision,
)


def run_agent[Inputs, Output: BaseModel](
    agent: Agent[Inputs, Output],
    inputs: Inputs,
    *,
    role: Role,
    ledger: Ledger,
    folder: Path,
) -> AgentResult[Output]:
    """Run one session of agent on role's model, with its prompt, inputs and tools only, under folder.

    A live_stack agent plays a run config; each reservation of role.budget settles: as reported, or all of it.
    """
    raise NotImplementedError
