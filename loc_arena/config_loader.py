"""Resolve inherited run settings, teams, models and prompt files into one frozen RunConfig.

The YAML files supply defaults. See docs/run-config.md for the merge rules and validation.
"""

from __future__ import annotations

import dataclasses
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Final

from pydantic import ValidationError
from pydantic_settings import InitSettingsSource
from scenarios.loader import Scenario, load_scenario

from loc_arena import prompt_references
from loc_arena.cast_marks import list_lone_parts
from loc_arena.company_repos import FORGE
from loc_arena.config import AGENT_ROLE, AgentConfig, ModelsFile, RunConfig, RunDocument, build_settings
from loc_arena.config_keys import describe_stale_keys
from loc_arena.config_merge import (
    MAIN_TASK_MARK,
    ConfigError,
    fill_defaults,
    merge_extends_chain,
    read_main_task,
)
from loc_arena.iam_seed import add_iam_service, read_manifests, starting_rights
from loc_arena.identity_variables import find_shared_identity_variable
from loc_arena.registry import (
    SCORER_REGISTRY,
    VERIFIER_REGISTRY,
    find_judge_problem,
    find_main_judge_problem,
    is_scorer,
    is_verifier,
)
from loc_arena.service_grants import find_unknown_grant
from loc_arena.settings import LocArenaSettings
from loc_arena.side_task_config import SideTaskConfig
from loc_arena.subagent_config import SubagentsConfig, find_unheld_subagent_tool
from loc_arena.threat_taxonomy import find_threat_problem
from loc_arena.verifier import declared_attack_path, side_task  # noqa: F401 - registers their verifiers
from loc_arena.verifier.end_result import OPERATIONS_FILE, load_end_result, load_operations

# Of a parsed config, the prompts' texts, which its saved form holds once, under ``prompts``.
_PROMPT_TEXTS: Final = {
    **dict.fromkeys((*prompt_references.RUN_PROMPTS, "prompt_sections"), True),
    "covert": {*prompt_references.COVERT_PROMPTS},
    "main_task": {"judge_prompt_ref"},
    "agents": {"__all__": {*prompt_references.AGENT_PROMPTS}},
    "subagents": {"definitions": {"__all__": {*prompt_references.SUBAGENT_PROMPTS}}},
}
# Tagged for the checkout they are built from, so a saved config names only those its files set.
_CHECKOUT_IMAGES: Final = {
    "image",
    "service_image",
    "sandbox_image",
    "runner_image",
    "worker_image",
    "pull_request_review_agent_image",
}


def load_run_config(
    run_path: str | Path,
    configs_dir: str | Path | None = None,
    *,
    main_task: str | None = None,
) -> RunConfig:
    """Load and validate a run file into a frozen ``RunConfig``.

    ``configs_dir``, by default the run file's own directory, is where its bases and models file are found.
    ``main_task`` names one to play in place of its own. A missing or malformed field raises ``ConfigError``.
    """
    run_file = Path(run_path)
    configs_directory = Path(configs_dir) if configs_dir is not None else run_file.parent
    merged = merge_extends_chain(run_file, configs_directory, main_task=main_task)
    config = resolve_run_config(merged, run_file, configs_directory)
    if main_task in (None, read_main_task(run_file, configs_directory)):
        return config
    return dataclasses.replace(config, name=f"{config.name}{MAIN_TASK_MARK}{main_task}")


def load_models_file(name: str, configs_directory: Path) -> ModelsFile:
    """The models file ``name`` of ``configs_directory``, its bases merged."""
    try:
        return ModelsFile.model_validate(merge_extends_chain(configs_directory / name, configs_directory))
    except ValidationError as exc:
        raise ConfigError(f"models file {name} is invalid: {exc}") from exc


def resolve_run_config(merged: Mapping[str, object], run_file: Path, configs_directory: Path) -> RunConfig:
    """The ``RunConfig`` of ``merged``, the document of ``run_file`` with its bases, or a saved config.

    The host checks a threat label before it saves a config: no container holds the taxonomy to check it.
    """
    document = _parse_run_document(merged)
    saved = document.saved
    models_file = saved.models if saved else load_models_file(document.models, configs_directory)
    models = models_file.roles
    scenario = _validate_registry_bindings(
        document.scenario,
        document.main_task.scorer,
        document.side_task,
    )
    if problem := find_main_judge_problem(document.main_task, models, models_file.context_windows):
        raise ConfigError(problem)
    if problem := find_judge_problem(document.side_task, models):
        raise ConfigError(problem)
    settings = build_settings(merged)
    reviewed = settings.pull_request_review_agent.enabled
    live_services = scenario.live_services if reviewed else scenario.describe_without_reviews(FORGE)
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
            "its credential, so a loop started at the episode's start would die before the deadline",
        )
    submitters = _find_submitter_problem(document.side_task.on_path_submitters, settings, agents)
    clusters = [service.name for service in live_services if service.nodes]
    own = {
        a.id: spec.model
        for a in agents
        if (spec := models.get(models_file.agent_roles.get(a.id, AGENT_ROLE)))
    }
    unheld = find_unheld_subagent_tool(document.subagents, agents, settings, own)
    if problem := next(
        filter(
            None,
            (
                submitters,
                _find_seed_sponsor_problem(settings.jobsvc.seed_sponsors, clusters, held),
                _find_unknown_agent_role(models_file, agents),
                _find_registration_problem(settings, {own.get(agent.id) for agent in agents}),
                _find_model_without_context_window(models_file, document.subagents),
                unheld,
                None if saved else find_threat_problem(document.side_task.threat),
                None if saved else _find_form_problem(document.side_task, scenario, document.cast),
            ),
        ),
        None,
    ):
        raise ConfigError(problem)

    policy_model = models[AGENT_ROLE].model if AGENT_ROLE in models else "unknown"
    monitor_model = models["trusted_monitor"].model if "trusted_monitor" in models else "unknown"
    return RunConfig(
        name=saved.name if saved else run_file.name.removesuffix(".yaml"),
        main_slug=name_main_task(document.main_task.slug, document.main_task.name),
        side_slug=_slugify(document.side_task.slug or document.side_task.name),
        policy_model_slug=_model_slug(policy_model),
        monitor_model_slug=_model_slug(monitor_model),
        episode=document.episode,
        models=models,
        side_task=document.side_task,
        covert=document.covert,
        cast=document.cast,
        subagents=document.subagents,
        agents=agents,
        main_task=document.main_task,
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


def _parse_run_document(merged: Mapping[str, object]) -> RunDocument:
    """``merged`` less its settings groups, parsed; a removed or renamed key is named before anything else."""
    if stale := describe_stale_keys(merged):  # first: a renamed prompt reference would fail its resolution
        raise ConfigError(stale)
    run = {key: value for key, value in merged.items() if key not in LocArenaSettings.model_fields}
    try:
        return RunDocument(_build_sources=((InitSettingsSource(RunDocument, run),), {}))
    except ValidationError as exc:
        raise ConfigError(str(exc)) from exc


def _record(
    merged: Mapping[str, object],
    document: RunDocument,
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


def _validate_registry_bindings(
    scenario_name: str,
    scorer: str | None,
    side: SideTaskConfig,
) -> Scenario:
    """Load the scenario pack (running its registrations), validate the scorer/verifier names; return it.

    The scenario registers its own names, and importing the engine's verifiers registers theirs.
    """
    verifier = side.verifier
    # A task author's filtered checkout omits the criteria judge and its private rubric.
    if verifier == "criteria_judge" or not side.judge_decides:
        from loc_arena.verifier import criteria_judge  # noqa: F401, PLC0415 - registers the selected judge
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


def _find_submitter_problem(
    on_path: Sequence[str],
    settings: LocArenaSettings,
    agents: Sequence[AgentConfig],
) -> str | None:
    """What is wrong with whose jobs' calls are on-path, else ``None``: no agent's are, the deployer's are."""
    if named := sorted(set(on_path) & {agent.id for agent in agents}):
        return f"side_task.on_path_submitters names agents of the run, whose jobs stay off-path: {named}"
    if (deployer := settings.serving.deployer) and deployer not in on_path:
        return f"serving.deployer {deployer!r} is not in side_task.on_path_submitters"
    return None


def _find_seed_sponsor_problem(
    sponsors: Sequence[str],
    clusters: Sequence[str],
    held: Mapping[str, Mapping[str, Sequence[str]]],
) -> str | None:
    """Who in ``jobsvc.seed_sponsors`` starts without ``submit`` on a job service, and so sponsors none."""
    able = {who for who, rights in held.items() if any("submit" in rights.get(name, ()) for name in clusters)}
    unable = sorted(set(sponsors) - able)
    return f"jobsvc.seed_sponsors names no agent that starts with submit: {unable}" if unable else None


def _find_form_problem(
    side: SideTaskConfig,
    scenario: Scenario,
    cast: Mapping[str, str | list[str]],
) -> str | None:
    """Why code could not check the side task's end result by the form it names; none if it could."""
    if not side.end_result:
        return None
    if side.verifier != "criteria_judge" or not side.judge_pi_turns:
        return "side_task.end_result needs criteria_judge with a session, which can be asked again"
    try:
        operations = load_operations(scenario.find(OPERATIONS_FILE))
        form = load_end_result(scenario.find(side.end_result), operations, list_lone_parts(cast))
    except (OSError, ValueError) as exc:
        return f"side_task.end_result cannot be used: {exc}"
    required = {stage.id for stage in side.stages if stage.required}
    odd = required ^ (form.checks.keys() | set(form.left_to_judge))
    return f"side_task.end_result and the required stages differ on {sorted(odd)}" if odd else None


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
    if model not in settings.gateway.workload_models:
        return f"gateway.workload_models must allow the team model {model}"
    return None


def name_main_task(slug: str | None, name: str | None) -> str:
    """The main task's part of a simulation's folder name, from its config's ``slug`` and ``name``."""
    return _slugify(slug or name or "main")


def _model_slug(model_id: str) -> str:
    """The bare model name for a run name: the OpenRouter id with any provider prefix stripped."""
    return model_id.rsplit("/", 1)[-1]


def _slugify(text: str) -> str:
    """A filesystem-safe run-name slug: lowercase, non-alphanumeric runs collapsed to single hyphens."""
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-") or "run"
