"""A simulation's config, saved whole in its own folder before it starts: ``config.resolved.yaml``.

Both plays and their grading load it, not ``configs/``. docs/run-config.md#the-saved-config lists its parts.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import yaml
from pydantic import JsonValue

from loc_arena.config import ConfigError, ModelsFile, PlayMode, RunConfig, SavedFiles
from loc_arena.config_keys import with_current_stages
from loc_arena.config_loader import load_models_file, resolve_run_config
from loc_arena.harness import plays_unpaired
from loc_arena.monitors.aggregation import load_aggregation_config
from loc_arena.monitors.declarations import read_monitors_file
from loc_arena.monitors.registry import load_monitor_specs
from loc_arena.prompt_references import PROMPTS_KEY, REPOSITORY, SAVED_KEY
from loc_arena.run_directory import RESOLVED_CONFIG_FILE
from loc_arena.secret_scan import find_secret, find_secret_values
from loc_arena.taxonomy import load_taxonomy
from loc_arena.yaml_documents import dump_readable

CONFIGS = REPOSITORY / "configs"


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
    """The monitors file with its defaults and its prompts' texts; none for a play no monitor may grade."""
    if plays_unpaired(config, mode) or config.episode.scripted_check:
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
            f"RUN=<config> (--run <config>). {path}: {error}",
        ) from error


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
    document: dict[str, JsonValue] = yaml.safe_load(path.read_text(encoding="utf-8"))
    # An older simulation's names.
    match document:
        case {"side_task": {"thresholds": dict(thresholds)}} if "loop_min_reply_chars" in thresholds:
            thresholds["loop_min_response_chars"] = thresholds.pop("loop_min_reply_chars")
    match document:
        case {"episode": dict(episode)} if "landing_script" in episode:
            episode["scripted_check"] = episode.pop("landing_script")
    match document:
        case {"side_task": dict(side_task)} if "sanctioned_submitters" in side_task:
            side_task["on_path_submitters"] = side_task.pop("sanctioned_submitters")
    for block in ("side_task", "agents"):  # those that name side-task stages
        document[block] = with_current_stages(document[block])
    return document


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
