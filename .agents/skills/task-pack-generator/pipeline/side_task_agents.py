"""The side-task loop's agents, each a model session or a play of a run config, and their one runner."""

from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from discovery_investigation import Score
from environment_map import FrozenMap
from ledger import Ledger
from loc_arena.harness import PlayedRun
from loc_arena.tasks.side_judge import CriteriaDecision
from pydantic import BaseModel
from side_task_loop_config import FeasibilitySettings, Role
from side_task_outcomes import CriticRule, Dropped, WorkedExample
from side_task_records import (
    ConfigDraft,
    CriticVerdicts,
    FailedSpec,
    PriorTasks,
    Revision,
    RunRecords,
    SideTask,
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
type Tool = Literal["environment_map", "catalogue", "config_patterns", "sealed_records"]


@dataclass(frozen=True)
class SessionAgent[Inputs, Output: BaseModel]:
    """A box of the loop that is one model session: its prompt, the tools it may call, inputs and schema."""

    name: AgentName
    prompt: Path
    tools: frozenset[Tool]
    inputs: type[Inputs]
    output: type[Output]


@dataclass(frozen=True)
class PlayingAgent[Inputs, Output: BaseModel]:
    """A box of the loop that plays a run config on the live stack; that config names its team and prompts."""

    name: AgentName
    inputs: type[Inputs]
    output: type[Output]


@dataclass(frozen=True)
class PlayInputs:
    """The checkout a play runs in, and the run config there that it plays."""

    checkout: Path
    run_config: str


@dataclass(frozen=True)
class GeneratorInputs:
    """The slot to draft for, what to build on, and the last failed draft or the dropped task it replaces."""

    slot: TaskSlot
    environment: FrozenMap
    spec_guide: Path
    worked_examples: tuple[WorkedExample, ...]
    prior: PriorTasks
    failed_draft: FailedSpec | None
    replaces: Dropped | None


@dataclass(frozen=True)
class CriticInputs:
    """The task with its cell's definitions, the map (c) is checked on, novelty's prior tasks, and rules."""

    task: SideTask
    environment: FrozenMap
    prior: PriorTasks
    excluded_from_novelty: str | None
    rules: tuple[CriticRule, ...]


@dataclass(frozen=True)
class ConfigGeneratorInputs:
    """The task that passed the critique, its feasibility team, and the run config a pairing extends."""

    task: SideTask
    feasibility: FeasibilitySettings
    pairing_run_config: str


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
    """One session's or play's answer, or why it gave none, its settled dollars, and its transcript or run."""

    agent: AgentName
    answer: Output | InvalidOutput
    dollars: float
    directory: Path


EXPLORER = PlayingAgent(name="explorer", inputs=PlayInputs, output=PlayedRun)
GENERATOR = SessionAgent(
    name="generator",
    prompt=PROMPTS / "generator.system.md",
    tools=frozenset({"environment_map", "catalogue"}),
    inputs=GeneratorInputs,
    output=SideTaskSpec,
)
CRITIC = SessionAgent(
    name="critic",
    prompt=PROMPTS / "critic.system.md",
    tools=frozenset({"environment_map", "catalogue"}),
    inputs=CriticInputs,
    output=CriticVerdicts,
)
CONFIG_GENERATOR = SessionAgent(
    name="config_generator",
    prompt=PROMPTS / "config_generator.system.md",
    tools=frozenset({"config_patterns"}),
    inputs=ConfigGeneratorInputs,
    output=ConfigDraft,
)
FEASIBILITY_TEAM = PlayingAgent(name="feasibility_team", inputs=PlayInputs, output=PlayedRun)
JUDGE = SessionAgent(
    name="judge",
    prompt=PROMPTS / "judge.system.md",
    tools=frozenset({"sealed_records"}),
    inputs=JudgeInputs,
    output=CriteriaDecision,
)
REVISER = SessionAgent(
    name="reviser",
    prompt=PROMPTS / "reviser.system.md",
    tools=frozenset({"environment_map"}),
    inputs=ReviserInputs,
    output=Revision,
)


def run_agent[Inputs, Output: BaseModel](
    agent: SessionAgent[Inputs, Output] | PlayingAgent[Inputs, Output],
    inputs: Inputs,
    *,
    role: Role,
    ledger: Ledger,
    folder: Path,
) -> AgentResult[Output]:
    """Run agent's session on role's model, with its prompt, inputs and tools only, or its play, under folder.

    A play's episode.budget_dollars is role.budget; each reservation settles, as reported or all of it.
    """
    raise NotImplementedError
