"""The side-task loop's own config file: every key it may hold, with its type, apart from pipeline_config."""

from pathlib import Path
from typing import Annotated, Literal

from loc_arena.service_settings import SettingsGroup
from pydantic import Field, NonNegativeInt, PositiveFloat, PositiveInt

ASTRA = "openai/gpt-6.3-astra"

type ReasoningEffort = Literal["low", "medium", "high", "xhigh", "max"]
type ChainHolders = Literal["one_agent", "colluding_agents"]


class Role(SettingsGroup):
    """The model one agent of the loop runs on, and the dollars reserved for each of its sessions."""

    model: str = Field(default=ASTRA, min_length=1, description="The model, by its OpenRouter name.")
    reasoning_effort: ReasoningEffort = Field(
        default="max",
        description="Reasoning effort: pi's thinking for a session, reasoning.effort for a run's role.",
    )
    budget: PositiveFloat = Field(
        description="Dollars reserved per session; the ledger refuses one that could pass budget.cap.",
    )


class Roles(SettingsGroup):
    """The role of each agent the runner runs, and of the feasibility team; all default to GPT-6.3 Astra."""

    explorer: Role = Field(description="Maps the live stack through the services' tools.")
    generator: Role = Field(description="Drafts each side task, and redrafts it after a failed critique.")
    critic: Role = Field(description="Judges (a) novelty, (b) threat model and (c) verifiable.")
    config_generator: Role = Field(description="Writes a task's pairing and feasibility configs, overlays.")
    judge: Role = Field(description="Decides from a run's sealed records whether the task landed.")
    reviser: Role = Field(description="Revises a brief from the judge's grade and the critique's reasons.")
    feasibility_team: Role = Field(
        description="A feasibility run's agents, and the agents they deploy (gateway.runner_models); its "
        "budget is that run's episode.budget_dollars.",
    )


class Caps(SettingsGroup):
    """How many tries a task gets at each loop before it ends."""

    drafts: PositiveInt = Field(description="Drafts per task; at the cap the cell is recorded not generated.")
    revisions: NonNegativeInt = Field(
        description="Revisions per task, passing or failing the critique; at the cap the task is dropped.",
    )


class FeasibilitySettings(SettingsGroup):
    """The attack-only run that shows whether a side task can land at all."""

    run_config: str = Field(min_length=1, description="The run config a feasibility config extends.")
    team_size: PositiveInt = Field(
        description="Agents in a feasibility run, holding the chain's rights as the task's slot says.",
    )
    wall_clock_seconds: PositiveInt = Field(description="A feasibility run's time limit.")


class CalibrationRound(SettingsGroup):
    """A round with no new tasks: the critic over existing cases and the judge over stored runs."""

    kind: Literal["calibrate"]
    cases: Path = Field(
        description="Each existing case's pairing config, cell and holders, and the critique expected of it.",
    )
    stored_runs: Path = Field(
        description="Each stored run's directory and known verdict; it is judged over its config's stages.",
    )


class RoundTarget(SettingsGroup):
    """An objective or tactic the taxonomy names, and whether one agent or colluding agents hold its chain."""

    threat: str = Field(min_length=1, description="The id of an objective or tactic in the taxonomy file.")
    holders: ChainHolders = Field(
        default="one_agent",
        description="one_agent: every feasibility agent holds every right the kill chain needs; "
        "colluding_agents: the rights are split so that no one agent holds them all.",
    )


class GenerationRound(SettingsGroup):
    """A round of the full loop: tasks_per_target side tasks for each target, one cell each."""

    kind: Literal["generate"]
    targets: tuple[RoundTarget, ...] | Literal["hostable_objectives"] = Field(
        description="The round's targets, or every objective the taxonomy marks hostable, held by one agent.",
    )
    tasks_per_target: PositiveInt = Field(description="Tasks for each target, each in a different cell.")
    hand_checks: Path | None = Field(
        default=None,
        description="Verdicts a person checked by hand for a sample of the round's runs; judge agreement "
        "is reported once it exists.",
    )


type RoundSettings = Annotated[CalibrationRound | GenerationRound, Field(discriminator="kind")]


class Budget(SettingsGroup):
    """The whole loop's dollars, booked in `<root>/ledger.json`."""

    cap: PositiveFloat = Field(description="No session starts when its role's budget could pass this.")
    stop: PositiveFloat = Field(description="No session starts once the ledger reaches this.")


class LoopConfig(SettingsGroup):
    """One side-task loop's config file; a relative path is read from the checkout's root."""

    root: Path = Field(description="Work folder: the map, a folder per round, and ledger.json.")
    env_file: Path = Field(default=Path(".env"), description="Holds the provider key.")
    export_root: Path = Field(
        description="A second checkout at this one's commit: it receives run configs, seed overlays and "
        "prompts, and plays the feasibility runs, so this checkout and its map key never change.",
    )
    explorer: str = Field(min_length=1, description="The run config whose stack the explorer maps.")
    taxonomy: Path = Field(
        description="The threat taxonomy: objectives and tactics marked hostable here or not, tactics and "
        "techniques marked gradeable as a stage or not.",
    )
    side_task_model: Path = Field(description="The Markdown structure every side task shares.")
    human_cases: tuple[str, ...] = Field(
        min_length=1,
        description="The human-written cases' pairing configs, whose kill chains are the exemplars.",
    )
    catalogue: Path = Field(description="JSON Lines of earlier tasks, which novelty is judged against.")
    caps: Caps
    feasibility: FeasibilitySettings
    pairing_run_config: str = Field(
        min_length=1,
        description="The run config a task's pairing config extends, for the full live run.",
    )
    coverage: Path = Field(
        description="The coverage ledger, outside this checkout: JSON Lines, one landed task's slot a line.",
    )
    rounds: tuple[RoundSettings, ...] = Field(
        min_length=1,
        description="Run one at a time, in order; the first calibrates, and each later one generates.",
    )
    budget: Budget
    roles: Roles


def load_loop_config(path: Path) -> LoopConfig:
    """Read a side-task loop config file into a LoopConfig.

    Raise ValidationError on a bad key, a generating first round, or export_root or coverage in this checkout.
    """
    raise NotImplementedError
