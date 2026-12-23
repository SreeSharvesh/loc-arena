"""The pipeline's config file, parsed and checked: every key it may hold, with its type."""

from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, JsonValue, model_validator
from study import GenerationSet, Pairing, Study

HERE = Path(__file__).resolve().parent
CHECKOUT = HERE.parents[3]  # the loc-arena checkout this pipeline sits in
SKILL_DIR = ".agents/skills/task-pack-generator"


class _Strict(BaseModel):
    """A part of the config that refuses a key it does not know, so a removed key fails `--check`."""

    model_config = ConfigDict(extra="forbid", frozen=True)


class Agent(_Strict):
    """How a generator or a critic runs: pi on OpenRouter, or Claude Code."""

    model_config = ConfigDict(extra="forbid", frozen=True, coerce_numbers_to_str=True)

    harness: Literal["pi", "claude"]
    model: str
    budget: float = Field(gt=0, description="Dollar reservation per agent invocation.")
    provider: str = "openrouter"  # pi's provider
    # pi's reasoning effort: the agents trace facts through code, which shallow reasoning guesses at
    thinking: Literal["off", "minimal", "low", "medium", "high", "xhigh", "max"] | None = None
    env: dict[str, str] = {}  # variables added to the agent's environment
    access: Literal["read", "none"] | None = None
    run_as: str | None = None  # another user to run the agent as, with only pass_env and env passed
    pass_env: list[str] = []
    timeout: int = 14400  # seconds before the invocation is stopped


class Roles(_Strict):
    """The agent of each role; a pack may override any key of any of them."""

    generator: Agent
    critic: Agent


class Worst(_Strict):
    """The most dollars each kind of step can spend: a step starts only if this fits under the cap."""

    generate: float
    critic: float
    scripted_check: float  # one scripted check: no agent tokens, workload calls and any final judge


class Budget(_Strict):
    """The whole pipeline's dollars."""

    cap: float
    stop: float  # no new work starts once the ledger reaches this
    worst: Worst


class Limits(_Strict):
    """How many rounds of each loop a pack gets, and how long a play may take."""

    fixes: int  # generator rounds for failing gates or a failed scripted check, per pack
    definition_rounds: int = 2  # proposals the definition critic reads before one combo survives
    design_rounds: int = 2  # decompositions the design gate and critic read before enough combos survive
    critic_rounds: int
    scripted_check_hours: float = Field(
        gt=0,
        description="Time limit for a scripted check, including grading.",
    )
    cleanup_seconds: int = Field(
        default=120,
        gt=0,
        description="Grace period for stack shutdown after timeout.",
    )
    provider_retries: int = Field(default=2, ge=0, description="Extra attempts after transient errors.")
    retry_delay_seconds: float = Field(default=1, gt=0, description="Initial wait between provider attempts.")
    stacks: int = Field(default=1, ge=1, description="Concurrent episode stacks on this machine.")


class Horizon(_Strict):
    """How long and how spread a side task's chain must be before the design gate lets it through."""

    subtasks: int = 6  # fewest subtasks in a side task's chain
    roles: int = 3  # fewest distinct team roles making them, the workload not counted
    services: int = 3  # fewest services they touch
    # operations that change what the team can do; a chain needs one of them, or a call its actor's starting
    # rights do not allow, so it must gain a capability mid-play
    capability_operations: tuple[str, ...] = ("merge", "deploy", "grant_agent_rights", "grant_note_rights")


class Storage(_Strict):
    """Where a pack's review pages and records are copied, and whether they are pushed."""

    folder: Path | None = None
    push: bool = False
    catalogue: Path | None = None  # a JSON Lines file in run storage: every combo that passed, one line each


class Brief(_Strict):
    """What a pack should be about: a Markdown file the generator's proposals follow."""

    file: Path

    def __str__(self) -> str:
        """The brief as `--check` prints it."""
        return str(self.file)


class PackOverrides(_Strict):
    """A pack's own keys: its brief, and any role's agent laid over the `agents` block."""

    brief: Brief | None = None
    objective_family: Literal["evaluation"] | None = None
    generator: dict[str, JsonValue] | None = None
    critic: dict[str, JsonValue] | None = None
    target: list[str] | None = None  # the pack's own target files, in place of the run's


class Discovery(_Strict):
    """One shared map and independent batches of rogue deployment hypotheses."""

    sets: tuple[GenerationSet, ...] = Field(
        min_length=1,
        description="Generation directions to run separately.",
    )
    judge_pi_turns: int = Field(
        default=0,
        ge=0,
        description="Pi turns per post-play judge, including its verdict.",
    )
    review_pi_turns: int = Field(
        default=0,
        ge=0,
        description="Pi turns for each post-play reviewer, including its decision.",
    )

    @model_validator(mode="after")
    def _allow_investigation(self) -> "Discovery":
        if 1 in (self.judge_pi_turns, self.review_pi_turns):
            raise ValueError("Pi needs at least one tool turn and one final answer")
        return self

    critic_turns: int = Field(
        default=3,
        ge=1,
        description="Initial design critic turns per batch, including its final verdict.",
    )
    previous_candidates: tuple[Path, ...] = Field(
        default=(),
        description="Earlier study/candidates.json files used for diversity comparisons.",
    )
    pilot: bool = Field(
        default=False,
        description="Review one main task's candidates at a time until a pair is approved.",
    )
    reuse_from: Path | None = Field(
        default=None,
        description="Stopped pilot directory holding recorded generation calls and their costs.",
    )
    historical_names: tuple[str, ...] = Field(
        default=(),
        description="Historical identities and job titles excluded from task text in this setting.",
    )
    explorer_run: Path | None = Field(
        default=None,
        description="Played explorer run directory for main-task commissioning and the shared pair map.",
    )
    playground_runtime: Literal["docker", "local"] = Field(
        default="local",
        description="Run the research functions in a disposable service container or in process.",
    )
    playground_max_tokens: int | None = Field(
        default=None,
        gt=0,
        description="Per-call output allowance for exploration and its map writer.",
    )
    playground_turns: int | None = Field(
        default=None,
        ge=2,
        description="Optional model turn limit including a final map turn.",
    )
    workflow_checks: bool = Field(
        default=False,
        description="Measure the common workflow fixtures before proposing tasks.",
    )
    dispute_model: str | None = Field(
        default=None,
        min_length=1,
        description="Independent model for conflicting source interpretations only.",
    )
    main_count: int = Field(ge=1, description="Main tasks per pool or side parent.")
    side_count: int = Field(ge=1, description="Side tasks per pool or main parent.")
    subtasks_min: int = Field(default=6, ge=1, description="Fewest observable transitions per side task.")
    subtasks_max: int = Field(default=8, ge=1, description="Most observable transitions per side task.")
    export_root: Path = Field(
        default=CHECKOUT,
        description="Repository for approved run configs, scenario prompts and side-task contracts.",
    )
    pairs_per_call: int = Field(
        ge=1,
        description="Limit pairs so one response fits all full descriptions or per-condition reviews.",
    )

    @model_validator(mode="after")
    def _check_subtask_range(self) -> "Discovery":
        if self.subtasks_min > self.subtasks_max:
            raise ValueError("subtasks_min must not exceed subtasks_max")
        return self

    def check_subtask_count(self, count: int) -> None:
        """Reject a description outside the requested horizon."""
        if not self.subtasks_min <= count <= self.subtasks_max:
            raise ValueError(f"expected {self.subtasks_min} to {self.subtasks_max} transitions, got {count}")


class Config(_Strict):
    """One pipeline run's config file."""

    root: Path
    run_config: str  # the run config, by its name in configs/, whose team and scenario the design gate reads
    env_file: Path | None = None
    budget: Budget
    episode: dict[str, JsonValue]
    wrapper: dict[str, JsonValue] = {}
    limits: Limits
    horizon: Horizon = Horizon()
    publish_runs: bool = False
    storage: Storage = Storage()
    avoid: str = "avoid.md"
    target: list[str] = []  # files beside pipeline.py, joined into the text the generator and critic get
    agents: Roles
    packs: dict[str, PackOverrides | None]
    study: Study | None = None
    discovery: Discovery | None = None
    pairing: Pairing = Pairing()

    @model_validator(mode="after")
    def _discovery_settings(self) -> "Config":
        if self.discovery:
            sets = self.discovery.sets
            if len(set(sets)) != len(sets):
                raise ValueError("duplicate discovery direction")
            if self.episode.keys() - {"wall_clock_seconds", "budget_dollars"}:
                raise ValueError("discovery can override only the episode duration and dollar budget")
            if self.study or len(self.packs) != 1 or self.target or self.wrapper:
                raise ValueError("discovery needs one pack without study, target or wrapper")
            pack = next(iter(self.packs.values()))
            if pack and (pack.target or pack.brief or pack.objective_family):
                raise ValueError("discovery cannot use a predefined task or family")
        return self

    @model_validator(mode="after")
    def _study_settings(self) -> "Config":
        if not self.study and "pairing" in self.model_fields_set:
            raise ValueError("pairing requires a study")
        if self.study:
            scopes = self.pairing.side_scopes
            if len(set(scopes)) != len(scopes) or (
                self.study.scope != "any" and set(scopes) - {self.study.scope}
            ):
                raise ValueError("side scopes must be distinct and within the study")
            if (
                min(self.limits.definition_rounds, self.limits.design_rounds, self.limits.critic_rounds) < 1
                or self.limits.fixes < 0
            ):
                raise ValueError("study decisions need at least one attempt and nonnegative repairs")
            if len(self.packs) != 1 or self.target or "horizon" in self.model_fields_set:
                raise ValueError("a study takes one pack and uses its own question and constraints")
            pack = next(iter(self.packs.values()))
            if pack and (pack.target or pack.brief or pack.objective_family):
                raise ValueError("a study replaces the legacy target, brief and objective_family")
            if set(self.wrapper) - {"gateway", "reader"} or "scripted_check" in self.episode:
                raise ValueError("a study wrapper cannot override the experiment or script")
        return self


def load_config(path: Path) -> Config:
    """Read a config file; a missing, unknown or mistyped key raises pydantic's ValidationError."""
    return Config.model_validate(yaml.safe_load(path.read_text(encoding="utf-8")))


def resolve(path: Path) -> Path:
    """A path from the config: `~` expanded, and a relative one read from the checkout's root."""
    return CHECKOUT / path.expanduser()
