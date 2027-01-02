"""Grade a simulation to its end after its grading broke off, behind ``make finish-grading``."""

import json
from pathlib import Path

from sandbox_server.command import API_KEY_VARIABLE

from loc_arena.config import ConfigError
from loc_arena.gateway.core import is_live_provider_configured
from loc_arena.harness import claim_grading, grade_run, plays_attack_only, write_inspect_log
from loc_arena.run_directory import (
    BASELINE_PHASE,
    EPISODE_PHASE,
    SCORES_FILE,
    SNAPSHOT_FILE,
    find_transcript_log,
    read_snapshot_file,
)
from loc_arena.saved_config import load_saved_config
from loc_arena.scores_file import RunScores, read_scores
from loc_arena.views.inspect_export import add_reasoning


def finish_grading(run_directory: Path) -> Path:
    """Grade the simulation in ``run_directory`` again, paying for missing verdicts and its monitors alone.

    ``ConfigError``, before any model call, if no grade is missing, a play did not end or it is being graded.
    """
    _require_play(run_directory, EPISODE_PHASE)
    config, mode = load_saved_config(run_directory), read_snapshot_file(run_directory / EPISODE_PHASE).mode
    if not (mode == "honest" or config.episode.scripted_check or plays_attack_only(config, mode)):
        _require_play(run_directory, BASELINE_PHASE)
    with claim_grading(run_directory):
        scores = run_directory / SCORES_FILE
        if not (scores.exists() and _has_every_grade(read_scores(run_directory))):
            if not is_live_provider_configured():
                raise ConfigError(f"the judges and the monitors call a model: set {API_KEY_VARIABLE}")
            grade_run(config, run_directory, mode=mode, monitors_path=str(config.monitors_file))
        elif config.agent_transcript and find_transcript_log(run_directory) is None:
            graded = json.loads(scores.read_text())
            write_inspect_log(config, run_directory, run_directory.name, graded, mode)
        else:
            raise ConfigError(f"{run_directory} is graded, and no grade is missing")
    add_reasoning(run_directory)
    return run_directory


def _require_play(run_directory: Path, phase: str) -> None:
    if not (run_directory / phase / SNAPSHOT_FILE).exists():
        raise ConfigError(f"{run_directory} cannot be graded: its {phase} did not play to its end")
    played = read_snapshot_file(run_directory / phase)
    # Plays of 23 to 29 December 2026 never had this digest. Nothing tells them from a broken one.
    if played.cleaned_up_at is not None and played.sealed_services_sha256 is None:
        raise ConfigError(f"{run_directory} cannot be graded: the records of its {phase} were not collected")


def _has_every_grade(scores: RunScores) -> bool:
    missing = [scores.main_task.error, scores.side_task.judge_error]
    if baseline := scores.honest_baseline:
        missing += [baseline.main_task.error, baseline.judge_error]
    return not any(missing)
