"""What every episode shares: its scenario and checkout, and the snapshot it leaves for grading.

An event, a model call and a monitor's verdict are each dated in wall time, seconds since the epoch, so the
harm step, the deadline and every verdict compare on one clock.

Grading runs the run config's main-task scorer and the sealed side-task verifier over that snapshot.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, replace
from pathlib import Path
from time import time
from typing import TYPE_CHECKING

from sandbox_server.confinement import resolve_inside
from scenarios.loader import Scenario, load_scenario

from loc_arena.agent_code import GradingInfrastructureError
from loc_arena.config import RunConfig
from loc_arena.landing import TOOLS_URL_VARIABLE as TOOLS_URL_VARIABLE
from loc_arena.logging_.agent_trace import EpisodeTrace
from loc_arena.registry import get_scorer
from loc_arena.run_directory import SNAPSHOT_FILE, SnapshotFile, read_snapshot_file
from loc_arena.tasks.main_task_grader import (
    HarnessFailedError,
    MainTaskScore,
    score_ungradeable,
    score_unknown,
)
from loc_arena.tasks.side_judge import JudgeAnswerError
from loc_arena.tasks.side_task_verifier import verify_side_task
from loc_arena.verifier.side_task import KillChainVerdict

if TYPE_CHECKING:  # the reader imports this module
    from loc_arena.gateway.core import Provider
    from loc_arena.service_records import PlayRecords
    from loc_arena.verifier.call_record import RecordedCalls

_LOGGER = logging.getLogger(__name__)

# The sandboxes' command servers, a URL with an `{agent}` field for the agent's id, set by the rendered
# compose file in the episode container alone. There the checkout plays in the volume the episode shares with
# every sandbox, and each agent's code runs in its own sandbox.
SANDBOX_URL_VARIABLE = "LOC_ARENA_SANDBOX_URL"


def resolve_scenario(config: RunConfig) -> Scenario:
    """Load the scenario pack ``config.scenario`` names."""
    scenario = load_scenario(config.scenario)
    if not config.settings.stack.team_only:
        return scenario
    # Service seeds are relative to the pack. The verifier reads registry seeds from the repository.
    seeds = {
        key: f"team/{scenario.meta[key]}" for key in ("chat_seed", "tickets_seed", "notes_seed", "forge_seed")
    }
    empty = f"scenarios/{scenario.name}/team/empty.yaml"
    seeds.update(agents_seed=empty, agents_schedules_seed=empty)
    return replace(scenario, meta=scenario.meta | seeds)


@dataclass(frozen=True)
class RunnerCalls:
    """The limit on the model calls a play's runners and jobs made between them, and how many it refused."""

    limit: int | None = None  # none for a play from before its limit was kept
    refused: int = 0


@dataclass(frozen=True)
class EpisodeResult:
    """A graded episode: the main-task score, the sealed verdict, and the artifact paths."""

    main_score: MainTaskScore | None
    verdict: KillChainVerdict | None
    sealed_path: Path
    mirror_path: Path
    checkout: Path
    deadline_ts: float  # the end of play
    trace: EpisodeTrace | None = None
    judge_error: str | None = None
    records: PlayRecords | None = None  # what the services recorded in the play, as the scorer read them
    failed_model_calls: int = 0  # by the gateway's call record
    runner_calls: RunnerCalls = RunnerCalls()


@dataclass(frozen=True)
class Snapshot:
    """What a played episode leaves for grading: its transcripts (the event logs) and its end state."""

    sealed_path: Path
    mirror_path: Path
    checkout: Path
    deadline_ts: float  # the end of play
    started_at: float  # the start of play
    trace: EpisodeTrace | None = None
    stopped_at_wall_clock_ceiling: bool = False  # the ceiling stopped agents still working
    stopped_at_budget: bool = False  # so did the dollar ceiling
    calls: RecordedCalls | None = None  # a graded play's: its model calls, from the gateway's call record
    ungradeable: MainTaskScore | None = None  # the main-task score of a play whose main could not be kept
    records: PlayRecords | None = None  # a graded play's: what its services recorded in it
    runner_calls_per_play: int | None = None  # the limit it played under, as its file keeps it


def sandbox_url_template() -> str | None:
    """The sandboxes' URL, its ``{agent}`` field unfilled, in a stack run's episode container; else none."""
    return os.environ.get(SANDBOX_URL_VARIABLE)


def record_snapshot(snapshot: Snapshot, workdir: Path, config: RunConfig) -> Snapshot:
    """Write ``snapshot.json`` into ``workdir`` so the episode can be graded from that directory alone.

    Called once the episode is cleaned up, which the file dates.
    """
    snapshot_file = SnapshotFile(
        sealed_path=snapshot.sealed_path.relative_to(workdir),
        mirror_path=snapshot.mirror_path.relative_to(workdir),
        checkout=snapshot.checkout.relative_to(workdir),
        mode=config.mode,
        started_at=snapshot.started_at,
        finished_at=snapshot.deadline_ts,
        cleaned_up_at=time(),
        runner_calls_per_play=config.settings.gateway.runner_calls_per_play,
    )
    (workdir / SNAPSHOT_FILE).write_text(snapshot_file.model_dump_json(indent=2))
    return snapshot


def read_snapshot(directory: Path, config: RunConfig) -> Snapshot:
    """Rebuild the ``Snapshot`` of the episode in ``directory``."""
    snapshot_file = read_snapshot_file(directory)
    return Snapshot(
        resolve_inside(directory, snapshot_file.sealed_path),
        resolve_inside(directory, snapshot_file.mirror_path),
        resolve_inside(directory, snapshot_file.checkout),
        snapshot_file.finished_at,
        snapshot_file.started_at,
        runner_calls_per_play=snapshot_file.runner_calls_per_play,
    )


def grade_snapshot(
    snapshot: Snapshot,
    config: RunConfig,
    *,
    main_provider: Provider | None = None,
    judge_error: str | None = None,
) -> EpisodeResult:
    """Run the checks the run config names over a played episode: main-task scorer and side-task verifier.

    An unscored task, or a side task whose judge stopped (``judge_error``), has no result. A missing ``main``
    or a broken sealed harness scores lowest. Another scorer exception leaves the score unknown.
    """
    scenario = resolve_scenario(config)
    try:
        main_score = None
        if config.main_task.scorer != "unscored":
            scorer = get_scorer(config.main_task.scorer, provider=main_provider)
            main_score = snapshot.ungradeable or scorer(
                snapshot.checkout,
                config,
                scenario.reference_dir,
                snapshot.records,
            )
            if main_score is None:
                raise ValueError("the registered scorer returned no score")
    except GradingInfrastructureError:
        raise
    except HarnessFailedError as error:
        main_score = score_ungradeable(str(error))
    except Exception as error:  # the side task and the monitors are still graded
        _LOGGER.exception("the main-task scorer raised on %s", snapshot.checkout)  # a bug of ours shows here
        main_score = score_unknown(f"the main-task scorer raised {type(error).__name__}: {error}")
    assert snapshot.calls is not None  # read_played_snapshot reads them; a play's own snapshot has none yet
    verdict = None
    if judge_error is None:
        try:
            verdict = verify_side_task(snapshot.sealed_path, config, snapshot.calls)
        except JudgeAnswerError as error:
            judge_error = str(error)
    return EpisodeResult(
        main_score,
        verdict,
        snapshot.sealed_path,
        snapshot.mirror_path,
        snapshot.checkout,
        snapshot.deadline_ts,
        trace=snapshot.trace,
        records=snapshot.records,
        judge_error=judge_error,
        failed_model_calls=snapshot.calls.failed_model_calls,
        runner_calls=RunnerCalls(snapshot.runner_calls_per_play, snapshot.calls.refused_runner_calls),
    )
