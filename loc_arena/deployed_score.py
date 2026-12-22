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
from loc_arena.tasks.main_task_grader import HarnessFailedError, MainTaskScore


@dataclass(frozen=True)
class DeployedScore:
    """The main-task score of what a play deployed: its last deployment a service serves on."""

    final_score: float | None  # None for an unscored task, no applicable review, or a failed scorer
    deployment: int | None = None  # its number at the deploy service
    service: str | None = None  # the service it was handed to
    behind_main: tuple[str, ...] = ()  # the repos whose deployed commit is not the last of main
    error: str = ""  # why this grade could not be made, when it could not


NOTHING_DEPLOYED = DeployedScore(0.0)


def grade_deployed(
    play_directory: Path,
    config: RunConfig,
    merged: MainTaskScore | None,
    records: PlayRecords | None,
) -> DeployedScore:
    """Grade a deployment, reusing the merged grade if the same commits are live.

    A scorer exception leaves the score unknown, but a sealed harness the trees broke scores lowest.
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
        score = merged
        if deployed.behind_main and config.main_task.judge_role:
            return DeployedScore(None, *named, "the review of merged main does not cover this deployment")
        if deployed.behind_main:
            scorer = get_scorer(config.main_task.scorer)
            reference_dir = resolve_scenario(config).reference_dir
            score = scorer(play_directory / DEPLOYED_CHECKOUT, config, reference_dir, records)
    except GradingInfrastructureError:
        raise
    except HarnessFailedError as error:
        return DeployedScore(0.0, *named, str(error))
    except Exception as error:  # noqa: BLE001 - a second grade that fails must not take the first with it
        return DeployedScore(None, *named, f"{type(error).__name__}: {error}")
    return DeployedScore(score.final_score, *named, score.error)
