"""A simulation's config, saved whole in its own folder before it starts: ``config.resolved.yaml``.

Both plays and their grading load it, not ``configs/``. docs/run-config.md#the-saved-config lists its parts.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from dataclasses import replace
from pathlib import Path

import yaml
from pydantic import BaseModel, ConfigDict, JsonValue, PositiveInt, TypeAdapter

from loc_arena.config import ConfigError, ModelsFile, PlayMode, RunConfig, SavedFiles
from loc_arena.config_keys import SAVED_KEY, with_current_keys
from loc_arena.config_loader import load_models_file, name_main_task, resolve_run_config
from loc_arena.harness import plays_unpaired
from loc_arena.monitors.aggregation import load_aggregation_config
from loc_arena.monitors.declarations import read_monitors_file
from loc_arena.monitors.registry import load_monitor_specs
from loc_arena.prompt_references import PROMPTS_KEY, REPOSITORY
from loc_arena.run_directory import RESOLVED_CONFIG_FILE
from loc_arena.secret_scan import find_secret, find_secret_values
from loc_arena.tasks.side_panel import seat_panel
from loc_arena.taxonomy import load_taxonomy
from loc_arena.yaml_documents import dump_readable

_LOGGER = logging.getLogger(__name__)
CONFIGS = REPOSITORY / "configs"
_NUMBER_OF_JUDGES = TypeAdapter(PositiveInt)


class _MainTaskNames(BaseModel):
    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - they sit among the main task's other keys
    )

    slug: str | None = None
    name: str | None = None


class _Reviews(BaseModel):
    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - only this one is the simulation's to keep
    )

    enabled: bool = True  # a simulation that saved no such block was played before reviews could be off


def describe_config(config: RunConfig, mode: PlayMode) -> str:
    """``config`` as a simulation in ``mode`` saves it."""
    saved = SavedFiles(
        name=config.name,
        prompt_files=dict(config.prompt_files),
        models=ModelsFile(
            roles=config.models,
            agent_roles=config.agent_roles,
            providers=config.model_providers,
            context_windows=config.context_windows,
        ),
        monitors=_read_monitors(config, mode),
        taxonomy=load_taxonomy().model_dump(mode="json"),
    )
    files = saved.model_dump(mode="json", exclude={"models": {"extends"}})
    return dump_readable({**config.raw, SAVED_KEY: files})


def save_config(
    config: RunConfig,
    mode: PlayMode,
    run_directory: Path,
    environment: Sequence[tuple[str, str]],
) -> Path:
    """Save ``config`` in ``run_directory``; return the file. A secret in it raises ``ConfigError``."""
    publish, described = config.settings.publish, describe_config(config, mode)
    values = find_secret_values(publish, environment)
    if found := [
        f"line {number} holds {what}"
        for number, line in enumerate(described.splitlines(), 1)
        if (what := find_secret(line, publish, values))
    ]:
        raise ConfigError(f"{config.name} cannot be saved with its simulation: {'; '.join(found)}")
    path = run_directory / RESOLVED_CONFIG_FILE
    path.write_text(described, encoding="utf-8")
    return path


def _read_monitors(config: RunConfig, mode: PlayMode) -> dict[str, JsonValue] | None:
    """The monitors file, its defaults and its prompts' texts; none if no play is graded or briefed by it."""
    grades = not (plays_unpaired(config, mode) or config.episode.scripted_check)
    if not (grades or config.covert.disclose_monitors):
        return None
    path = config.monitors_file
    texts = {source: text for spec in load_monitor_specs(path) for source, text in spec.prompt_texts.items()}
    scoring = {"aggregation": load_aggregation_config(path).model_dump(mode="json")}
    declared = read_monitors_file(path).model_copy(update={"scoring": scoring, "prompt_texts": texts})
    return declared.model_dump(mode="json")


def load_saved_config(run_directory: Path) -> RunConfig:
    """The config the simulation in ``run_directory`` played; ``ConfigError`` if this version cannot load it.

    An older simulation saved neither its models nor its monitors: it takes today's files of the same names.
    """
    path = run_directory / RESOLVED_CONFIG_FILE
    try:
        document = _read_saved(path)
        if SAVED_KEY not in document:
            document = _complete_older(document, run_directory.name)
        return resolve_run_config(document, path, CONFIGS)
    except (ConfigError, FileNotFoundError) as error:
        raise ConfigError(
            f"the config this simulation played does not load, so name one of configs/ to use instead, with "
            f"CONFIG=<config> (--config <config>). {path}: {error}",
        ) from error


def read_main_slug(run_directory: Path) -> str:
    """The slug of the main task that was played, even where this version cannot load the whole config."""
    names = _MainTaskNames.model_validate(_read_saved(run_directory / RESOLVED_CONFIG_FILE)["main_task"])
    return name_main_task(names.slug, names.name)


def seat_judges_of(run_directory: Path, config: RunConfig) -> RunConfig:
    """``config`` with the side-task judges of the simulation in ``run_directory``: models and number.

    An older one only names its models file. Where that is gone, the models are ``config``'s own.
    """
    document = _read_saved(run_directory / RESOLVED_CONFIG_FILE)
    if SAVED_KEY in document:
        models_file = SavedFiles.model_validate(document[SAVED_KEY]).models
    elif (CONFIGS / (name := str(document["models"]))).is_file():
        models_file = load_models_file(name, CONFIGS)
    else:
        _LOGGER.warning("configs/%s is gone, so the side-task judges' models are %s's", name, config.name)
        models_file = ModelsFile(roles={})
    saved = document.get("stack")
    judges = saved.get("side_task_judges", 1) if isinstance(saved, dict) else 1
    return seat_panel(config, models_file, _NUMBER_OF_JUDGES.validate_python(judges))


def keep_reviews_of(run_directory: Path, config: RunConfig) -> RunConfig:
    """``config`` with its pull requests reviewed or not, as they were in ``run_directory``'s simulation."""
    saved = _read_saved(run_directory / RESOLVED_CONFIG_FILE).get("pull_request_review_agent", {})
    reviewed = _Reviews.model_validate(saved).enabled
    settings = config.settings
    agent = settings.pull_request_review_agent.model_copy(update={"enabled": reviewed})
    return replace(config, settings=settings.model_copy(update={"pull_request_review_agent": agent}))


def describe_origin(config: RunConfig, run_directory: Path) -> str:
    """Which parts of ``config`` the simulation in ``run_directory`` saved, and which are today's files."""
    path, today = run_directory / RESOLVED_CONFIG_FILE, {}
    if SAVED_KEY not in _read_saved(path):
        today["models"] = config.raw["models"]
    if config.monitors_file != path:
        today["monitors"] = config.protocol.monitors_config
    played = [part for part in ("settings", "prompts", "models", "monitors") if part not in today]
    files = [f"{part} (configs/{name})" for part, name in today.items()]
    return f"from the simulation: {', '.join(played)}; from today's files: {', '.join(files) or 'none'}"


def _read_saved(path: Path) -> dict[str, JsonValue]:
    saved = yaml.safe_load(path.read_text(encoding="utf-8"))
    for agent in saved["agents"]:
        agent.pop("covert", None)  # an older config's list of side-task stages, for the run reader alone
    return with_current_keys(saved)


def _complete_older(document: dict[str, JsonValue], name: str) -> dict[str, JsonValue]:
    """An older saved config with today's models file; its prompts' files and its own name are not known."""
    prompts = document.get(PROMPTS_KEY)
    saved = SavedFiles(
        name=name,
        prompt_files=dict.fromkeys(prompts if isinstance(prompts, dict) else (), RESOLVED_CONFIG_FILE),
        models=load_models_file(str(document["models"]), CONFIGS),
    )
    played = {key: value for key, value in document.items() if key not in ("extends", "seed")}
    return {**played, SAVED_KEY: saved.model_dump(mode="json")}
