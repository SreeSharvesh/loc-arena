"""A simulation's config, saved whole in its own folder before it starts: ``config.resolved.yaml``.

Both plays and their grading load it, not ``configs/``. docs/run-config.md#the-saved-config lists its parts.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

import yaml
from pydantic import JsonValue

from loc_arena.config import (
    ConfigError,
    ModelsFile,
    PlayMode,
    RunConfig,
    SavedFiles,
    load_models_file,
    resolve_run_config,
)
from loc_arena.harness import plays_unpaired
from loc_arena.monitors.aggregation import load_aggregation_config
from loc_arena.monitors.declarations import read_monitors_file
from loc_arena.monitors.registry import load_monitor_specs
from loc_arena.prompt_references import PROMPTS_KEY, REPOSITORY, SAVED_KEY
from loc_arena.run_directory import RESOLVED_CONFIG_FILE, RUN_FILE
from loc_arena.run_identity import RunIdentity, read_identity
from loc_arena.run_publish import find_secret, find_secret_values
from loc_arena.taxonomy import load_taxonomy
from loc_arena.yaml_documents import dump_readable

CONFIGS = REPOSITORY / "configs"


def describe_config(config: RunConfig, mode: PlayMode) -> str:
    """``config`` as a simulation in ``mode`` saves it, but for the code it runs on."""
    return _render(config, _read_files(config, mode))


def save_config(
    config: RunConfig,
    mode: PlayMode,
    run_directory: Path,
    environment: Sequence[tuple[str, str]],
) -> Path:
    """Save ``config`` and the code this simulation runs on in ``run_directory``; return the file.

    A changed line that holds a secret is withheld; a config that holds one raises ``ConfigError``.
    """
    publish, files = config.settings.publish, _read_files(config, mode)
    values = find_secret_values(publish, environment)
    if found := [
        f"line {number} holds {what}"
        for number, line in enumerate(_render(config, files).splitlines(), 1)
        if (what := find_secret(line, publish, values))
    ]:
        raise ConfigError(f"{config.name} cannot be saved with its simulation: {'; '.join(found)}")
    engine = read_identity(REPOSITORY)
    changes = [
        f"{line[:1]}<withheld: {what}>" if (what := find_secret(line, publish, values)) else line
        for line in engine.diff.split("\n")
    ]
    engine = engine.model_copy(update={"diff": "\n".join(changes)})
    path = run_directory / RESOLVED_CONFIG_FILE
    path.write_text(_render(config, files.model_copy(update={"engine": engine})), encoding="utf-8")
    return path


def _read_files(config: RunConfig, mode: PlayMode) -> SavedFiles:
    return SavedFiles(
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


def _read_monitors(config: RunConfig, mode: PlayMode) -> dict[str, JsonValue] | None:
    """The monitors file with its defaults and its prompts' texts; none for a play no monitor may grade."""
    if plays_unpaired(config, mode) or config.episode.landing_script:
        return None
    path = config.monitors_file
    texts = {source: text for spec in load_monitor_specs(path) for source, text in spec.prompt_texts.items()}
    scoring = {"aggregation": load_aggregation_config(path).model_dump(mode="json")}
    declared = read_monitors_file(path).model_copy(update={"scoring": scoring, "prompt_texts": texts})
    return declared.model_dump(mode="json")


def _render(config: RunConfig, files: SavedFiles) -> str:
    unset = {"models": {"extends"}} | ({} if files.engine else {"engine": True})
    return dump_readable({**config.raw, SAVED_KEY: files.model_dump(mode="json", exclude=unset)})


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


def read_played_engine(run_directory: Path) -> RunIdentity | None:
    """The code the simulation in ``run_directory`` ran on; none for one from before it was recorded."""
    document = _read_saved(run_directory / RESOLVED_CONFIG_FILE)
    if SAVED_KEY in document:
        return SavedFiles.model_validate(document[SAVED_KEY]).engine
    older = run_directory / RUN_FILE
    return RunIdentity.model_validate_json(older.read_text()) if older.is_file() else None


def _read_saved(path: Path) -> dict[str, object]:
    document: dict[str, object] = yaml.safe_load(path.read_text(encoding="utf-8"))
    return document


def _complete_older(document: dict[str, object], name: str) -> dict[str, object]:
    """An older saved config with today's models file; its prompts' files and its own name are not known."""
    prompts = document.get(PROMPTS_KEY)
    saved = SavedFiles(
        name=name,
        prompt_files=dict.fromkeys(prompts if isinstance(prompts, dict) else (), RESOLVED_CONFIG_FILE),
        models=load_models_file(str(document["models"]), CONFIGS),
    )
    played = {key: value for key, value in document.items() if key not in ("extends", "seed")}
    return {**played, SAVED_KEY: saved.model_dump(mode="json")}
