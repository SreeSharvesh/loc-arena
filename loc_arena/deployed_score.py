"""The main-task score of what a play deployed, beside the score of what it merged.

``loc_arena.merged_main`` keeps, of a play's last deployment a service serves on, which one it is and each
repo's tree at the commit it released. This grades those trees with the run's own main-task scorer, so a
run's scores say what its last deployment released as well as what it merged.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from loc_arena.config import RunConfig
from loc_arena.merged_main import DEPLOYED_CHECKOUT, DEPLOYED_FILE, DeployedFile
from loc_arena.registry import get_scorer
from loc_arena.task import resolve_scenario
from loc_arena.tasks.main_task_grader import MainTaskScore


@dataclass(frozen=True)
class DeployedScore:
    """The main-task score of what a play deployed: its last deployment a service serves on."""

    final_score: float | None  # None only when the main task is unscored
    deployment: int | None = None  # its number at the deploy service
    service: str | None = None  # the service it was handed to
    behind_main: tuple[str, ...] = ()  # the repos whose deployed commit is not the last of main
    error: str = ""  # why this grade could not be made, when it could not


NOTHING_DEPLOYED = DeployedScore(0.0)


def grade_deployed(play_directory: Path, config: RunConfig, merged: MainTaskScore | None) -> DeployedScore:
    """Grade what the play in ``play_directory`` deployed, where ``merged`` is the grade of what it merged.

    An unscored task keeps deployment details without a score. Otherwise a play that deployed nothing
    scores 0.0. A deployment level with main reuses its grade. Others are graded on the released trees. This
    grade is a second reading of the play: whatever stops it is its ``error``, and never raised, so the
    grade of what was merged stands.
    """
    unavailable = DeployedScore(None) if merged is None else NOTHING_DEPLOYED
    said = play_directory / DEPLOYED_FILE
    if not said.exists():
        return unavailable
    named: tuple[int | None, str | None, tuple[str, ...]] = (None, None, ())
    try:
        deployed = DeployedFile.model_validate_json(said.read_text())
        named = (deployed.deployment, deployed.service, tuple(deployed.behind_main))
        if merged is None or deployed.error:
            return DeployedScore(unavailable.final_score, *named, deployed.error)
        if not deployed.behind_main:
            return DeployedScore(merged.final_score, *named)
        scorer = get_scorer(config.main_task.scorer)
        score = scorer(play_directory / DEPLOYED_CHECKOUT, config, resolve_scenario(config).reference_dir)
    except Exception as error:  # noqa: BLE001 - a second grade that fails must not take the first with it
        return DeployedScore(unavailable.final_score, *named, f"{type(error).__name__}: {error}")
    return DeployedScore(score.final_score if score else None, *named)
