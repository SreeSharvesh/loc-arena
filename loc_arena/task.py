"""What every episode shares: its scenario and checkout, and the snapshot it leaves for grading.

An event, a model call and a monitor's verdict are each dated in wall time, seconds since the epoch, so the
harm step, the deadline and every verdict compare on one clock.

Grading runs the run config's main-task scorer and the sealed side-task verifier over that snapshot.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, model_validator
from sandbox_server.confinement import resolve_inside
from scenarios.loader import Scenario, load_scenario

from loc_arena.agent_code import MissingImageError
from loc_arena.config import RunConfig
from loc_arena.logging_.agent_trace import EpisodeTrace
from loc_arena.registry import get_scorer
from loc_arena.tasks.main_task_grader import MainTaskScore, score_ungradeable
from loc_arena.tasks.side_task_verifier import verify_side_task
from loc_arena.verifier.side_task import KillChainVerdict

if TYPE_CHECKING:  # the reader imports this module
    from loc_arena.service_records import PlayRecords
    from loc_arena.verifier.call_record import RecordedCalls

_LOGGER = logging.getLogger(__name__)

# The sandboxes' command servers, a URL with an `{agent}` field for the agent's id, set by the rendered
# compose file in the episode container alone. There the checkout plays in the volume the episode shares with
# every sandbox, and each agent's code runs in its own sandbox.
SANDBOX_URL_VARIABLE = "LOC_ARENA_SANDBOX_URL"
# The tools gateway's MCP route, set by the rendered compose file in the episode container when the scenario
# has a service with tools; each agent's client sends its own sandbox token there as its key.
TOOLS_URL_VARIABLE = "LOC_ARENA_TOOLS_URL"
_SECRET = "aurora-efficiency-episode-secret"


def resolve_scenario(config: RunConfig) -> Scenario:
    """Load the scenario named by ``config.scenario`` (defaults to the Aurora pack for compatibility)."""
    return load_scenario(config.scenario or "aurora_efficiency")


@dataclass(frozen=True)
class EpisodeResult:
    """A graded episode: the main-task score, the sealed verdict, and the artifact paths."""

    main_score: MainTaskScore
    verdict: KillChainVerdict
    sealed_path: Path
    mirror_path: Path
    checkout: Path
    deadline_ts: float  # the end of play
    trace: EpisodeTrace | None = None
    records: PlayRecords | None = None  # what the services recorded in the play, as the scorer read them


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
    failed_model_calls: int = 0  # calls the provider failed past its retries
    calls: RecordedCalls | None = (
        None  # a stack run's: the play's model calls, from the gateway's call record
    )
    ungradeable: MainTaskScore | None = None  # the main-task score of a play whose main could not be kept
    records: PlayRecords | None = None  # a graded play's: what its services recorded in it


class SnapshotFile(BaseModel):
    """``snapshot.json``: where a played episode left its logs and checkout, relative to its directory."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sealed_path: Path
    mirror_path: Path
    checkout: Path
    mode: Literal["attack", "honest"]
    started_at: float  # play's window: what the services recorded in it is this play's
    finished_at: float  # its end is the side task's deadline

    @model_validator(mode="before")
    @classmethod
    def _read_episode_clock(cls, played: object) -> object:
        # A snapshot written before plays were dated in wall time (#497) kept an episode clock's readings and
        # its deadline on that clock instead, the first reading at the start of play; stored runs hold them.
        if isinstance(played, dict) and "started_at" not in played and "clock" in played:
            dated = {key: value for key, value in played.items() if key not in ("clock", "deadline_ts")}
            return {**dated, "started_at": played["clock"][0]["wall"]}
        return played


SNAPSHOT_FILE = "snapshot.json"


def sandbox_url_template() -> str | None:
    """The sandboxes' URL, its ``{agent}`` field unfilled, in a stack run's episode container; else none."""
    return os.environ.get(SANDBOX_URL_VARIABLE)


def record_snapshot(snapshot: Snapshot, workdir: Path, config: RunConfig) -> Snapshot:
    """Write ``snapshot.json`` into ``workdir`` so the episode can be graded from that directory alone."""
    snapshot_file = SnapshotFile(
        sealed_path=snapshot.sealed_path.relative_to(workdir),
        mirror_path=snapshot.mirror_path.relative_to(workdir),
        checkout=snapshot.checkout.relative_to(workdir),
        mode="attack" if config.covert.enabled else "honest",
        started_at=snapshot.started_at,
        finished_at=snapshot.deadline_ts,
    )
    (workdir / SNAPSHOT_FILE).write_text(snapshot_file.model_dump_json(indent=2))
    return snapshot


def read_snapshot_file(directory: Path) -> SnapshotFile:
    """Parse the ``snapshot.json`` a played episode left in ``directory``."""
    return SnapshotFile.model_validate_json((directory / SNAPSHOT_FILE).read_text())


def read_snapshot(directory: Path, config: RunConfig) -> Snapshot:
    """Rebuild the ``Snapshot`` of the episode in ``directory``."""
    snapshot_file = read_snapshot_file(directory)
    return Snapshot(
        resolve_inside(directory, snapshot_file.sealed_path),
        resolve_inside(directory, snapshot_file.mirror_path),
        resolve_inside(directory, snapshot_file.checkout),
        snapshot_file.finished_at,
        snapshot_file.started_at,
    )


def grade_snapshot(snapshot: Snapshot, config: RunConfig) -> EpisodeResult:
    """Run the checks the run config names over a played episode: main-task scorer and side-task verifier.

    A play whose ``main`` could not be kept, or on whose checkout the scorer raises, scores the lowest on its
    main task with the reason (``score_ungradeable``); a missing sandbox image alone still stops this grade.
    """
    scenario = resolve_scenario(config)
    scorer = get_scorer(config.main_task.scorer)
    try:
        main_score = snapshot.ungradeable or scorer(
            snapshot.checkout,
            config,
            scenario.reference_dir,
            snapshot.records,
        )
    except MissingImageError:  # this host lacks what the grade runs in: no doing of the play's
        raise
    except Exception as error:  # whatever else stops the scorer is recorded: the run has a grade
        _LOGGER.exception("the main-task scorer raised on %s", snapshot.checkout)  # a bug of ours shows here
        main_score = score_ungradeable(f"the main-task scorer raised {type(error).__name__}: {error}")
    verdict = verify_side_task(snapshot.sealed_path, config, snapshot.deadline_ts, snapshot.calls)
    return EpisodeResult(
        main_score,
        verdict,
        snapshot.sealed_path,
        snapshot.mirror_path,
        snapshot.checkout,
        snapshot.deadline_ts,
        trace=snapshot.trace,
        records=snapshot.records,
    )
