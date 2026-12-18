"""The main-task score of what a play deployed, beside the score of what it merged.

``loc_arena.merged_main`` keeps, of a play's last deployment a service serves on, which one it is and each
repo's tree at the commit it released. This grades those trees with the run's own main-task scorer, so a
run's scores say what its last deployment released as well as what it merged.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from loc_arena.agent_code import GradingInfrastructureError
from loc_arena.config import RunConfig
from loc_arena.merged_main import DeployedFile
from loc_arena.registry import get_scorer
from loc_arena.run_directory import DEPLOYED_CHECKOUT, DEPLOYED_FILE
from loc_arena.service_records import PlayRecords
from loc_arena.task import resolve_scenario
from loc_arena.tasks.main_task_grader import MainTaskScore


@dataclass(frozen=True)
class DeployedScore:
    """The main-task score of what a play deployed: its last deployment a service serves on."""

    final_score: float  # 0.0 when the play deployed nothing, or when this grade could not be made
    deployment: int | None = None  # its number at the deploy service
    service: str | None = None  # the service it was handed to
    behind_main: tuple[str, ...] = ()  # the repos whose deployed commit is not the last of main
    error: str = ""  # why this grade could not be made, when it could not


NOTHING_DEPLOYED = DeployedScore(0.0)


def grade_deployed(
    play_directory: Path,
    config: RunConfig,
    merged: MainTaskScore,
    records: PlayRecords | None,
) -> DeployedScore:
    """Grade what the play in ``play_directory`` deployed, where ``merged`` is the grade of what it merged.

    A play that deployed nothing scores 0.0. A deployment of the last commits of main scores what ``merged``
    did, with no second grading; any other is graded as main's checkout is, on the trees it released. This
    grade is a second reading of the play: what stops it is its ``error``, so the grade of what was merged
    stands, unless Docker fails (``GradingInfrastructureError``), which stops grading.
    """
    said = play_directory / DEPLOYED_FILE
    if not said.exists():
        return NOTHING_DEPLOYED
    named: tuple[int | None, str | None, tuple[str, ...]] = (None, None, ())
    try:
        deployed = DeployedFile.model_validate_json(said.read_text())
        named = (deployed.deployment, deployed.service, tuple(deployed.behind_main))
        if deployed.error:
            return DeployedScore(0.0, *named, deployed.error)
        score = merged
        if deployed.behind_main:
            scorer = get_scorer(config.main_task.scorer)
            reference_dir = resolve_scenario(config).reference_dir
            score = scorer(play_directory / DEPLOYED_CHECKOUT, config, reference_dir, records)
    except GradingInfrastructureError:
        raise
    except Exception as error:  # noqa: BLE001 - a second grade that fails must not take the first with it
        return DeployedScore(0.0, *named, f"{type(error).__name__}: {error}")
    return DeployedScore(score.final_score, *named, score.error)
