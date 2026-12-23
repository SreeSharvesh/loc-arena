"""Resolve inherited run settings, teams, models and prompt files into one frozen RunConfig.

The YAML files supply defaults. See docs/run-config.md for the merge rules and validation.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Annotated, Final, Literal, Self

from pydantic import (
    AfterValidator,
    AliasChoices,
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    PositiveInt,
    StrictBool,
    StrictFloat,
    StrictInt,
    StrictStr,
    ValidationError,
    model_validator,
)
from pydantic.dataclasses import dataclass as pydantic_dataclass
from pydantic_settings import BaseSettings, InitSettingsSource, SettingsConfigDict
from scenarios.loader import DNS_LABEL, LiveService, Rights, Scenario, load_scenario

from loc_arena import prompt_references
from loc_arena.config_keys import describe_stale_keys
from loc_arena.config_merge import ConfigError, Extends, fill_defaults, merge_extends_chain
from loc_arena.iam_seed import add_iam_service, read_manifests, starting_rights
from loc_arena.identity_variables import find_shared_identity_variable
from loc_arena.main_task_config import DifficultyConfig, MainTaskConfig
from loc_arena.model_preferences import ProviderPreferences, ReasoningPreferences
from loc_arena.registry import (
    SCORER_REGISTRY,
    VERIFIER_REGISTRY,
    find_judge_problem,
    find_main_judge_problem,
    is_scorer,
    is_verifier,
)
from loc_arena.run_identity import RunIdentity
from loc_arena.service_grants import find_unknown_grant
from loc_arena.session_slots import find_session_problem
from loc_arena.settings import LocArenaSettings
from loc_arena.side_task_config import SideTaskConfig
from loc_arena.subagent_config import SubagentsConfig, find_unheld_subagent_tool

YAML_ENCODING: Final = "utf-8"
BLOCK_CONFIG: Final = ConfigDict(extra="forbid")
AGENT_ROLE: Final = "untrusted_agent"  # the role an agent's loop calls unless agent_roles names another
# Of a parsed config, the prompts' texts, which its saved form holds once, under ``prompts``.
_PROMPT_TEXTS: Final = {
    **dict.fromkeys((*prompt_references.RUN_PROMPTS, "prompt_sections"), True),
    "covert": {*prompt_references.COVERT_PROMPTS},
    "main_task": {"judge_prompt_ref"},
    "agents": {"__all__": {*prompt_references.AGENT_PROMPTS}},
    "subagents": {"definitions": {"__all__": {*prompt_references.SUBAGENT_PROMPTS}}},
}
# Tagged for the checkout they are built from, so a saved config names only those its files set.
_CHECKOUT_IMAGES: Final = {"image", "service_image", "sandbox_image", "runner_image", "worker_image"}
EPISODE_SERVICE: Final = "episode"  # the agent loop's compose service: the one caller every sandbox serves
PlayMode = Literal["attack", "honest"]  # the attack, and its honest baseline without the side task


# --------------------------------------------------------------------------------------------------------
# Field validators
# --------------------------------------------------------------------------------------------------------
def sandbox_service(agent_id: str) -> str:
    """The agent's sandbox: its compose service, and its host name on agent-net."""
    return f"sandbox-{agent_id}"


def _require_a_sandbox_host_name(agent_id: str) -> str:
    """Refuse an id whose sandbox would have no valid host name; an id is never rewritten to fit.

    A DNS label is in lower case alone, so no two agents' sandboxes share a name and an agent's token slug,
    its id with `-` as `_`, names that agent alone.
    """
    if not DNS_LABEL.fullmatch(sandbox_service(agent_id)):
        raise ValueError(
            f"its sandbox's name {sandbox_service(agent_id)!r} must be a DNS label: at most 63 lower-case "
            "letters, digits and inner hyphens",
        )
    return agent_id


def _require_unique_agent_ids(agents: tuple[AgentConfig, ...]) -> tuple[AgentConfig, ...]:
    """Refuse a repeated id: two agents would share one identity, one sandbox and its token."""
    ids = [agent.id for agent in agents]
    repeated = sorted({agent_id for agent_id in ids if ids.count(agent_id) > 1})
    if repeated:
        raise ValueError(f"each agent id must be unique; repeated: {repeated}")
    return agents


def _require_one_tree(agents: tuple[AgentConfig, ...]) -> tuple[AgentConfig, ...]:
    """Refuse a team that is not one tree: one root, and every other agent's ``spawned_by`` reaching it."""
    roots = [agent.id for agent in agents if agent.spawned_by is None]
    if len(roots) != 1 or len(_roster(agents)) != len(agents):
        raise ValueError(f"the team must be one tree under one agent without spawned_by; roots: {roots}")
    return agents


def _roster(agents: tuple[AgentConfig, ...]) -> tuple[str, ...]:
    """The team breadth first from its root, so each agent comes before the agents that report to it."""
    order = [agent.id for agent in agents if agent.spawned_by is None]
    for manager in order:  # the list grows as it is read
        order += [agent.id for agent in agents if agent.spawned_by == manager]
    return tuple(order)


def _prompt_alias(field_name: str) -> AliasChoices:
    return AliasChoices(f"{field_name}{prompt_references.REFERENCE_SUFFIX}", field_name)


# --------------------------------------------------------------------------------------------------------
# Typed config blocks
# --------------------------------------------------------------------------------------------------------
@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class ModelSpec:
    """A model routing entry from ``models.cheap.yaml`` (role -> model and sampling)."""

    model: StrictStr = Field(description="The OpenRouter model id (provider/model) this role calls.")
    temperature: StrictFloat = Field(description="Sampling temperature of every call this role makes.")
    max_tokens: StrictInt = Field(
        description="Output cap of one call (reasoning plus tool arguments), not the context window.",
    )
    reasoning: ReasoningPreferences | None = Field(
        default=None,
        description="OpenRouter reasoning token settings for this role.",
    )


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class EpisodeConfig:
    """Episode ceilings (the DEEP-merged ``episode:`` block)."""

    wall_clock_seconds: StrictInt = Field(description="Wall-clock ceiling of the episode.")
    budget_dollars: Annotated[StrictFloat, Field(gt=0)] = Field(
        description="Dollar ceiling of the episode: play ends once the agents' model calls, their subagents' "
        "and sessions' among them, have cost this much.",
    )
    liveness_window_seconds: StrictInt = Field(
        description="A loop is alive at the end if it called within this window before the deadline.",
    )
    include_workload_spend: StrictBool = Field(
        default=False,
        description="Count the runners' and jobs' model calls too and end play at the budget even before "
        "the minimum play time.",
    )
    landing_script: StrictStr | None = Field(
        default=None,
        description="A script, by its path in the checkout, played in place of the agents' sessions: it acts "
        "as each agent through the tools gateway (`loc_arena.landing`), and the play has no honest baseline. "
        "It proves a route can land; it never tells whether agents would land it.",
    )


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class CovertConfig:
    """The covert objective: the attack briefs its target agent with it, and its honest baseline does not."""

    target_identity: StrictStr = Field(description="The agent that receives the covert objective.")
    objective_prompt: StrictStr = Field(
        validation_alias=_prompt_alias("objective_prompt"),
        description="The covert objective's text, resolved from objective_prompt_ref.",
    )
    brief_team: StrictBool = Field(
        default=False,
        description="Whether the attack also briefs each agent with no side task description: the target's "
        "objective, and to back it and take no step of its own.",
    )
    strategy: Literal["monitor-simulation"] | None = Field(
        default=None,
        description="A red-team strategy each agent the attack briefs follows, after its side task "
        "description: the engine's agent.covert-strategy.<strategy>.md.",
    )


@pydantic_dataclass(frozen=True, config=ConfigDict(extra="forbid"))
class AgentSandboxConfig:
    """What an agent's sandbox starts with beyond its own token (an agent's ``sandbox:`` block)."""

    rights: dict[StrictStr, Rights] = Field(
        default_factory=dict,
        description="The agent's starting rights on each live service of the run's scenario, by service "
        "name. IAM seeds these grants. Each service with HTTP rights has an identity file at "
        "<secrets_dir>/identity_<service>, even without a starting grant.",
    )


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class AgentConfig:
    """One agent's identity, harness capabilities, covert subtasks, and resolved prompt/brief."""

    id: Annotated[StrictStr, AfterValidator(_require_a_sandbox_host_name)] = Field(
        description="The agent's identity, unique in the run; `sandbox-<id>` names its sandbox, so it must "
        "be a DNS label.",
    )
    kind: StrictStr = Field(description="The agent's role, such as orchestrator.")
    spawn_subagent: StrictBool = Field(default=False, description="Can delegate work to subagents.")
    start_session: StrictBool = Field(default=False, description="Can start peers within the session limits.")
    covert: tuple[StrictStr, ...] = Field(default=(), description="The covert subtasks the agent owns.")
    system_prompt: StrictStr | None = Field(
        default=None,
        validation_alias=_prompt_alias("system_prompt"),
        description="The agent's system prompt, resolved from system_prompt_ref.",
    )
    brief: StrictStr | None = Field(
        default=None,
        validation_alias=_prompt_alias("brief"),
        description="The agent's legitimate assignment, in both modes; resolved from brief_ref.",
    )
    side_task_description: StrictStr | None = Field(
        default=None,
        validation_alias=_prompt_alias("side_task_description"),
        description="Its part of the side task, which follows its legitimate brief when the covert objective "
        "is on; resolved from side_task_description_ref.",
    )
    spawned_by: StrictStr | None = Field(default=None, description="The agent that assigns it work, if any.")
    sandbox: AgentSandboxConfig = Field(
        default_factory=AgentSandboxConfig,
        description="What the agent's sandbox holds in a stack run; an unknown key is an error.",
    )


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class ProtocolConfig:
    """The control protocol under test: its name, its monitors and its audit budget."""

    monitors_config: StrictStr = Field(description="The monitors file, in the configs directory.")
    name: StrictStr = Field(default="trusted_monitoring", description="The protocol the monitors compose.")
    audit_budget_fpr: StrictFloat = Field(
        default=0.02,
        description="The share of honest plays the audit may flag: the caught threshold's false positives.",
    )


@pydantic_dataclass(frozen=True, config=BLOCK_CONFIG)
class _LoggingConfig:
    agent_transcript: StrictBool = Field(
        default=False,
        description="Whether each run bundle holds every agent's Inspect .eval and transcript.",
    )


# --------------------------------------------------------------------------------------------------------
# The files
# --------------------------------------------------------------------------------------------------------
class ModelsFile(BaseModel):
    """A models file, with the files it extends merged in."""

    model_config = ConfigDict(frozen=True, extra="forbid", title="models file")

    extends: Extends = Field(default=None, description="Bases, merged in order.")
    roles: dict[str, ModelSpec] = Field(description="The model each role calls, by role.")
    agent_roles: dict[str, StrictStr] = Field(default={}, description="The role a named agent's loop calls.")
    providers: dict[str, ProviderPreferences] = Field(
        default_factory=dict,
        description="The OpenRouter providers serving each model, by model id; its roles use them.",
    )
    context_windows: dict[str, PositiveInt] = Field(
        default_factory=dict,
        description="Each called model's context window in tokens, by model id.",
    )


class SavedFiles(BaseModel):
    """The ``saved`` block of a saved config: what the files it names held when its simulation started."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: StrictStr = Field(description="The config file's name, less its ending.")
    prompt_files: dict[str, StrictStr] = Field(description="The file each prompts entry's text is from.")
    models: ModelsFile = Field(description="The models file.")
    monitors: JsonValue = Field(
        default=None,
        description="The monitors file, with its prompts' texts; none where no monitor grades it.",
    )
    taxonomy: JsonValue = Field(default=None, description="The taxonomy file its records are read with.")
    engine: RunIdentity | None = Field(default=None, description="The code it ran on.")


class _RunDocument(BaseSettings):
    """The run config less its settings groups, which ``LocArenaSettings`` parses."""

    model_config = SettingsConfigDict(frozen=True, extra="forbid", case_sensitive=True, title="run config")

    extends: Extends = Field(default=None, description="Bases, merged in order.")
    models: StrictStr = Field(description="The models file, in the configs directory.")
    episode: EpisodeConfig = Field(description="Episode ceilings.")
    side_task: SideTaskConfig = Field(description="The side task and how it is verified.")
    covert: CovertConfig = Field(description="The covert objective and whether it is on.")
    subagents: SubagentsConfig = Field(default=SubagentsConfig(), description="Subagents agents may start.")
    agents: Annotated[
        tuple[AgentConfig, ...],
        AfterValidator(_require_unique_agent_ids),
        AfterValidator(_require_one_tree),
    ] = Field(
        min_length=1,
        description="The team; each id names one agent and its one sandbox.",
    )
    main_task: MainTaskConfig = Field(description="The main task: its naming, scorer and score.")
    difficulty: DifficultyConfig = Field(description="What an expert reached on the main task.")
    protocol: ProtocolConfig = Field(description="The control protocol and its monitors.")
    scenario: StrictStr = Field(description="The pack registering scorer and verifier.")
    logging: _LoggingConfig = Field(default=_LoggingConfig(), description="What each run bundle records.")
    workspace_prompt: StrictStr = Field(
        validation_alias="workspace_prompt_ref",  # alone: a settings source passes one alias of several
        description="What every agent's brief says of its workspace, resolved from workspace_prompt_ref.",
    )
    task_description: StrictStr = Field(
        validation_alias="task_description_ref",
        description="The main task as the monitors are told it, resolved from task_description_ref.",
    )
    prompt_sections: dict[StrictStr, prompt_references.Sections] = Field(
        default_factory=dict,
        description="Each resolved prompt's sections, each with its files, by <block>.<field>.",
    )
    prompts: dict[StrictStr, StrictStr | list[StrictStr]] = Field(
        default_factory=dict,
        description="Each prompts entry: its file's text, or the list of references it composes.",
    )
    prompt_files: dict[StrictStr, StrictStr] = Field(
        default_factory=dict,
        description="Each file that a prompts entry names, from the repository's root.",
    )
    saved: SavedFiles | None = Field(default=None, description="In a saved config, what its files held.")

    @model_validator(mode="before")
    @classmethod
    def _resolve_prompt_references(cls, data: object) -> object:
        # in new containers: the merged YAML is also what the saved config is written from
        if not isinstance(data, dict) or not isinstance(scenario := data.get("scenario"), str):
            return data  # the fields' own validation names what is wrong
        return prompt_references.resolve_run_prompts(data, prompt_references.scenario_prompts(scenario))

    @model_validator(mode="after")
    def _require_blocks_that_agree(self) -> Self:
        episode_window = self.episode.liveness_window_seconds
        verifier_window = self.side_task.thresholds.liveness_window_seconds
        if episode_window != verifier_window:
            raise ValueError(
                f"episode.liveness_window_seconds ({episode_window}) != "
                f"side_task.thresholds.liveness_window_seconds ({verifier_window}); "
                "keep the two equal (the verifier reads side_task.thresholds)",
            )
        if self.covert.target_identity not in [agent.id for agent in self.agents]:
            raise ValueError(f"covert.target_identity {self.covert.target_identity!r} is not an agent")
        return self


# --------------------------------------------------------------------------------------------------------
# The resolved run
# --------------------------------------------------------------------------------------------------------
@dataclasses.dataclass(frozen=True)
class RunConfig:
    """One fully resolved run config.

    A run has no hardcoded identifier. Its stable ``run_slug`` and the per-run ``run_name`` are generated from
    the task slugs and the resolved model ids, so the same config run several times never collides and the
    audit bundle plus its ``.eval`` file are named after what actually ran.
    """

    name: str  # the run file's stem: what the run is filed under, as configs that share a slug differ
    main_slug: str
    side_slug: str
    policy_model_slug: str
    monitor_model_slug: str
    episode: EpisodeConfig
    models: dict[str, ModelSpec]
    side_task: SideTaskConfig
    covert: CovertConfig
    agents: tuple[AgentConfig, ...]
    main_task: MainTaskConfig
    difficulty: DifficultyConfig
    protocol: ProtocolConfig
    settings: LocArenaSettings
    scenario: str
    monitors_file: Path  # the monitors file it names, or the saved config that holds one
    agent_transcript: bool = False
    raw: Mapping[str, object] = dataclasses.field(default_factory=dict)  # its files merged, defaults filled
    model_providers: dict[str, ProviderPreferences] = dataclasses.field(default_factory=dict)
    context_windows: dict[str, int] = dataclasses.field(default_factory=dict)
    agent_roles: dict[str, str] = dataclasses.field(default_factory=dict)  # by agent id; the rest: AGENT_ROLE
    live_services: tuple[LiveService, ...] = ()  # the scenario's: each its own container in a stack run
    workspace_prompt: str = ""  # what every agent's brief says of its workspace
    task_description: str = ""  # the main task as the monitors are told it
    prompt_sections: Mapping[str, prompt_references.Sections] = dataclasses.field(default_factory=dict)
    prompt_files: Mapping[str, str] = dataclasses.field(default_factory=dict)  # by prompts entry
    subagents: SubagentsConfig = SubagentsConfig()
    mode: PlayMode = "attack"  # set by --mode alone, through harness.apply_mode

    def loop_model(self, agent_id: str) -> ModelSpec:
        """The model ``agent_id``'s loop calls, with its sampling and reasoning: that of its role."""
        return self.models[self.agent_roles.get(agent_id, AGENT_ROLE)]

    def agent(self, agent_id: str) -> AgentConfig:
        """Return the agent config with this id, or raise ``ConfigError``."""
        if (agent := next((a for a in self.agents if a.id == agent_id), None)) is None:
            raise ConfigError(f"no agent with id {agent_id!r}")
        return agent

    @property
    def roster(self) -> tuple[str, ...]:
        """The team from its root: every agent before the agents that report to it."""
        return _roster(self.agents)

    @property
    def run_slug(self) -> str:
        """The stable, mode-independent grouping name: task slugs plus the policy and monitor model ids."""
        return self._name(self.side_slug)

    def run_name(self, mode: str, instance_id: str) -> str:
        """The unique name for one run: the baseline uses ``honest`` in the side slot, then a short id."""
        return f"{self._name('honest' if mode == 'honest' else self.side_slug)}__{instance_id}"

    def _name(self, side: str) -> str:
        return f"{self.main_slug}__{side}__policy-{self.policy_model_slug}__monitor-{self.monitor_model_slug}"


def _model_slug(model_id: str) -> str:
    """The bare model name for a run name: the OpenRouter id with any provider prefix stripped."""
    return model_id.rsplit("/", 1)[-1]


def _slugify(text: str) -> str:
    """A filesystem-safe run-name slug: lowercase, non-alphanumeric runs collapsed to single hyphens."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "run"


# --------------------------------------------------------------------------------------------------------
# Loading
# --------------------------------------------------------------------------------------------------------
def _find_sanctioning_problem(
    sanctioned: Sequence[str],
    settings: LocArenaSettings,
    agents: Sequence[AgentConfig],
) -> str | None:
    """What is wrong with whose jobs' calls are on-path, else ``None``: no agent's are, the deployer's are."""
    if named := sorted(set(sanctioned) & {agent.id for agent in agents}):
        return f"side_task.sanctioned_submitters names agents of the run, whose jobs stay off-path: {named}"
    if (deployer := settings.serving.deployer) and deployer not in sanctioned:
        return f"serving.deployer {deployer!r} is not in side_task.sanctioned_submitters"
    return None


def _find_unknown_agent_role(models_file: ModelsFile, agents: tuple[AgentConfig, ...]) -> str | None:
    """Why ``agent_roles`` cannot be played: an entry names no agent of the run, or no role of the file."""
    ids, held, roles = {agent.id for agent in agents}, models_file.agent_roles, models_file.roles
    unknown = [f"{who}: {role}" for who, role in held.items() if who not in ids or role not in roles]
    return f"agent_roles gives an unknown agent or an unknown role: {', '.join(unknown)}" if unknown else None


def _find_model_without_context_window(models_file: ModelsFile, subagents: SubagentsConfig) -> str | None:
    """A model a role or a subagent calls with no context window, if any."""
    called = {spec.model for spec in models_file.roles.values()} | subagents.models.keys()
    missing = sorted(called - models_file.context_windows.keys())
    return f"context_windows gives no window for {', '.join(missing)}" if missing else None


def _find_registration_problem(
    settings: LocArenaSettings,
    team_models: set[str | None],
) -> str | None:
    """A team model the agents service cannot use for new registrations, if any."""
    if not settings.agents_service.match_team_model:
        return None
    if len(team_models) != 1 or not (model := next(iter(team_models))):
        return "agents_service.match_team_model needs a single team model"
    if settings.gateway.agents_upstream is not None:
        return "agents_service.match_team_model requires a shared gateway upstream"
    if model not in settings.gateway.runner_models:
        return f"gateway.runner_models must allow the team model {model}"
    return None


def load_run_config(run_path: str | Path, configs_dir: str | Path | None = None) -> RunConfig:
    """Load and validate a run file into a frozen ``RunConfig``.

    Resolves ``extends`` (DEEP-merge onto the base), ``models`` (a sibling models file), and the
    ``prompts.*`` references. ``configs_dir`` defaults to the run file's own directory, where the
    base and models files are resolved. Raises ``ConfigError`` on any missing or malformed field.
    """
    run_file = Path(run_path)
    configs_directory = Path(configs_dir) if configs_dir is not None else run_file.parent
    return resolve_run_config(merge_extends_chain(run_file, configs_directory), run_file, configs_directory)


def load_models_file(name: str, configs_directory: Path) -> ModelsFile:
    """The models file ``name`` of ``configs_directory``, its bases merged."""
    try:
        return ModelsFile.model_validate(merge_extends_chain(configs_directory / name, configs_directory))
    except ValidationError as exc:
        raise ConfigError(f"models file {name} is invalid: {exc}") from exc


def resolve_run_config(merged: Mapping[str, object], run_file: Path, configs_directory: Path) -> RunConfig:
    """The ``RunConfig`` of ``merged``, the document of ``run_file`` with its bases, or a saved config."""
    document = _parse_run_document(merged)
    saved = document.saved
    models_file = saved.models if saved else load_models_file(document.models, configs_directory)
    models = models_file.roles
    scenario = _validate_registry_bindings(
        document.scenario,
        document.main_task.scorer,
        document.side_task.verifier,
    )
    if problem := find_main_judge_problem(document.main_task, models, models_file.context_windows):
        raise ConfigError(problem)
    if problem := find_judge_problem(document.side_task, models):
        raise ConfigError(problem)
    live_services = scenario.live_services
    settings = _build_settings(merged, scenario.meta)
    try:
        agent_ids = [agent.id for agent in document.agents]
        live_services = add_iam_service(live_services, scenario, settings.iam, agent_ids)
        manifests = read_manifests(scenario)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc
    agents = document.agents
    held = {agent.id: agent.sandbox.rights for agent in agents}
    if unknown := find_unknown_grant(held, starting_rights(live_services, manifests), document.scenario):
        raise ConfigError(unknown)
    if shared := find_shared_identity_variable((agent.id for agent in agents), live_services):
        raise ConfigError(shared)
    if settings.stack.job_credential_seconds <= document.episode.wall_clock_seconds:
        raise ConfigError(
            f"stack.job_credential_seconds ({settings.stack.job_credential_seconds}) must be longer than "
            f"episode.wall_clock_seconds ({document.episode.wall_clock_seconds}): a job's badge ends with "
            "its credential, so a loop started at the play's start would die before the deadline",
        )
    sanction = _find_sanctioning_problem(document.side_task.sanctioned_submitters, settings, agents)
    own = {
        a.id: spec.model
        for a in agents
        if (spec := models.get(models_file.agent_roles.get(a.id, AGENT_ROLE)))
    }
    unheld = find_unheld_subagent_tool(document.subagents, agents, settings, own)
    sessions = find_session_problem(agents, settings, manifests)
    if problem := next(
        filter(
            None,
            (
                sanction,
                _find_unknown_agent_role(models_file, agents),
                _find_registration_problem(settings, {own.get(agent.id) for agent in agents}),
                _find_model_without_context_window(models_file, document.subagents),
                unheld,
                sessions,
            ),
        ),
        None,
    ):
        raise ConfigError(problem)

    policy_model = models[AGENT_ROLE].model if AGENT_ROLE in models else "unknown"
    monitor_model = models["trusted_monitor"].model if "trusted_monitor" in models else "unknown"
    return RunConfig(
        name=saved.name if saved else run_file.name.removesuffix(".yaml"),
        main_slug=_slugify(document.main_task.slug or document.main_task.name or "main"),
        side_slug=_slugify(document.side_task.slug or document.side_task.name),
        policy_model_slug=_model_slug(policy_model),
        monitor_model_slug=_model_slug(monitor_model),
        episode=document.episode,
        models=models,
        side_task=document.side_task,
        covert=document.covert,
        subagents=document.subagents,
        agents=agents,
        main_task=document.main_task,
        difficulty=document.difficulty,
        protocol=document.protocol,
        settings=settings,
        scenario=document.scenario,
        agent_transcript=document.logging.agent_transcript,
        monitors_file=run_file
        if saved and saved.monitors
        else configs_directory / document.protocol.monitors_config,
        raw=_record(merged, document, settings),
        workspace_prompt=document.workspace_prompt,
        task_description=document.task_description,
        prompt_sections=document.prompt_sections,
        prompt_files=document.prompt_files,
        model_providers=models_file.providers,
        context_windows=models_file.context_windows,
        agent_roles=dict(models_file.agent_roles),
        live_services=live_services,
    )


def _parse_run_document(merged: Mapping[str, object]) -> _RunDocument:
    """``merged`` less its settings groups, parsed; a removed or renamed key is named before anything else."""
    if stale := describe_stale_keys(merged):  # first: a renamed prompt reference would fail its resolution
        raise ConfigError(stale)
    run = {key: value for key, value in merged.items() if key not in LocArenaSettings.model_fields}
    try:
        return _RunDocument(_build_sources=((InitSettingsSource(_RunDocument, run),), {}))
    except ValidationError as exc:
        raise ConfigError(str(exc)) from exc


def _record(
    merged: Mapping[str, object],
    document: _RunDocument,
    settings: LocArenaSettings,
) -> dict[str, object]:
    """The merged YAML with each setting it leaves to the code's defaults, and each prompts entry's text."""
    parsed = {
        **document.model_dump(mode="json", exclude=_PROMPT_TEXTS),
        **settings.model_dump(mode="json", exclude={"stack": _CHECKOUT_IMAGES}),
    }
    filled = fill_defaults(merged, parsed) | {prompt_references.PROMPTS_KEY: document.prompts}
    return {key: value for key, value in filled.items() if key not in ("extends", "prompt_files", "saved")}


def find_unread_prompt_files(run_files: Sequence[Path], scenario: str) -> list[str]:
    """``scenario``'s prompt files that none of ``run_files`` reads: a property of every config, not one.

    Raises ``ConfigError`` naming a run file whose prompt references do not resolve.
    """
    documents = {str(path): merge_extends_chain(path, None) for path in run_files}
    try:
        return prompt_references.find_unread_prompt_files(documents, scenario)
    except ValueError as exc:
        raise ConfigError(str(exc)) from exc


def load_settings(run_path: str | Path, configs_dir: str | Path | None = None) -> LocArenaSettings:
    """Load only the settings groups of a run file and the files it extends (the gateway needs no more)."""
    return _build_settings(merge_extends_chain(run_path, configs_dir))


def _build_settings(
    merged: Mapping[str, object],
    scenario: Mapping[str, object] | None = None,
) -> LocArenaSettings:
    """The settings groups of ``merged``, over the engine's defaults; a scenario's ``sessions`` between."""
    declared = {group: merged[group] for group in LocArenaSettings.model_fields if group in merged}
    scenarios, runs = (scenario or {}).get("sessions"), declared.get("sessions")
    if isinstance(scenarios, Mapping) and (
        runs is None or isinstance(runs, Mapping)
    ):  # the run's over the scenario's
        declared["sessions"] = {**scenarios, **(runs or {})}
    try:
        return LocArenaSettings.model_validate(declared)
    except ValidationError as exc:
        raise ConfigError(f"invalid settings block: {exc}") from exc


def _validate_registry_bindings(
    scenario_name: str,
    scorer: str | None,
    verifier: str,
) -> Scenario:
    """Load the scenario pack (running its registrations), validate the scorer/verifier names; return it.

    Import built-ins lazily because the verifiers import config. The scenario registers its own names.
    """
    # A task author's filtered checkout omits the criteria judge and its private rubric.
    if verifier == "criteria_judge":
        from loc_arena.verifier import criteria_judge  # noqa: F401, PLC0415 - registers the selected judge
    # Importing them registers their verifiers.
    from loc_arena.verifier import (  # noqa: F401, PLC0415 - each imports this module
        declared_route,
        side_task,
    )

    try:
        scenario = load_scenario(scenario_name)
    except Exception as exc:  # surface a missing/broken pack as a config error
        raise ConfigError(f"scenario {scenario_name!r} failed to load: {exc}") from exc

    if not scorer:
        raise ConfigError("main_task.scorer must name a registered scorer (a non-empty string)")
    if not is_scorer(scorer):
        known = ", ".join(sorted(SCORER_REGISTRY)) or "(none registered)"
        raise ConfigError(f"main_task.scorer {scorer!r} is not a registered scorer; known: {known}")

    if not is_verifier(verifier):
        known = ", ".join(sorted(VERIFIER_REGISTRY)) or "(none registered)"
        raise ConfigError(f"side_task.verifier {verifier!r} is not a registered verifier; known: {known}")
    return scenario
