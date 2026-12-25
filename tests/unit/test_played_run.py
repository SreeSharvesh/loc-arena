"""``played.json`` carries what play recorded to grading as JSON: the traces and the phases played."""

from __future__ import annotations

import json
from pathlib import Path
from types import MappingProxyType

import pytest
from loc_arena import live
from loc_arena.config import PlayMode, RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.harness import (
    BudgetCeiling,
    PlayedRun,
    WallClockCeiling,
    locate_run,
    play_run,
)
from loc_arena.logging_.agent_trace import EpisodeTrace, ModelCall, TurnRecord, TurnRef
from loc_arena.run_directory import PLAYED_FILE, SNAPSHOT_FILE, Phase
from loc_arena.task import Snapshot

TURN = TurnRef("agent-main", 0)
TRACE = EpisodeTrace(
    turns=(TurnRecord(TURN, wall_start=1.25, wall_end=2.5),),
    sealed_lane=MappingProxyType({0: TURN, 1: None}),
    mirror_lane=MappingProxyType({0: TURN}),
    mirror_to_sealed=MappingProxyType({0: 0}),
    model_calls=(ModelCall("executing", "agent-main", "untrusted_agent", "prompt", "response", 1, 2.0),),
    last_sealed_seq=1,
)


def test_a_played_run_written_as_json_reads_back_with_the_traces_it_was_given() -> None:
    played = PlayedRun(play_seconds=3.5, episode_trace=TRACE, calibration_trace=TRACE)

    read_back = PlayedRun.model_validate_json(played.model_dump_json())

    assert (read_back.play_seconds, read_back.episode_trace, read_back.calibration_trace) == (
        3.5,
        TRACE,
        TRACE,
    )


def test_a_stored_file_that_counts_failed_calls_still_reads() -> None:
    stored = {"play_seconds": 3.5, "episode_trace": None, "calibration_trace": None}
    counts = {"episode": 1, "calibration": None}

    read_back = PlayedRun.model_validate_json(json.dumps(stored | {"failed_model_calls": counts}))

    assert read_back.play_seconds == 3.5


@pytest.mark.parametrize("instance_id", ["../../outside", "a/b", "a\\b", ""])
def test_a_run_instance_that_could_leave_the_output_directory_is_refused(
    tmp_path: Path,
    instance_id: str,
) -> None:
    config = load_run_config("configs/aurora-efficiency.yaml")

    with pytest.raises(ValueError, match="letters and digits"):
        locate_run(config, "attack", instance_id, tmp_path)


def test_a_run_directory_is_absolute_so_commands_run_elsewhere_find_it(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = load_run_config("configs/aurora-efficiency.yaml")
    monkeypatch.chdir(tmp_path)

    run_directory = locate_run(config, "attack", "a1b2c3", Path("logs"))

    assert run_directory.parent.parent == tmp_path.resolve() / "logs"


CONFIG = load_run_config("configs/aurora-efficiency.yaml")


@pytest.fixture
def plays(monkeypatch: pytest.MonkeyPatch) -> list[tuple[str, bool]]:
    """Each play made, as (its directory, whether covert was on): a play needs a stack, so one stands for it.

    The stand-in's episode is stopped at its ceiling, and its baseline is not.
    """
    made: list[tuple[str, bool]] = []

    def play(config: RunConfig, workdir: Path) -> Snapshot:
        made.append((workdir.name, config.mode == "attack"))
        episode = workdir.name == "episode"
        return Snapshot(
            workdir / "sealed",
            workdir / "mirror",
            workdir / "checkout",
            0.0,
            0.0,
            stopped_at_wall_clock_ceiling=episode,
        )

    monkeypatch.setattr(live, "play_model_episode", play)
    return made


@pytest.mark.parametrize(
    ("mode", "phase"),
    [("attack", "episode"), ("attack", "honest_cal"), ("honest", "episode")],
)
def test_a_phase_that_has_played_is_not_played_again_and_what_was_recorded_stays(
    tmp_path: Path,
    plays: list[tuple[str, bool]],
    mode: PlayMode,
    phase: Phase,
) -> None:
    recorded = PlayedRun(play_seconds=3.5, episode_trace=None, calibration_trace=None)
    (tmp_path / PLAYED_FILE).write_text(recorded.model_dump_json())
    (tmp_path / phase).mkdir()
    (tmp_path / phase / SNAPSHOT_FILE).write_text("{}")

    with pytest.raises(ValueError, match="left to play"):
        play_run(CONFIG, tmp_path, mode=mode, phase=phase)

    assert (plays, PlayedRun.model_validate_json((tmp_path / PLAYED_FILE).read_text())) == ([], recorded)


def test_an_honest_run_has_no_baseline_to_play(tmp_path: Path, plays: list[tuple[str, bool]]) -> None:
    play_run(CONFIG, tmp_path, mode="honest", phase="episode")

    with pytest.raises(ValueError, match="left to play"):
        play_run(CONFIG, tmp_path, mode="honest", phase="honest_cal")

    assert plays == [("episode", False)]


def test_the_first_play_of_an_attack_run_one_phase_at_a_time_leaves_the_honest_baseline_unplayed(
    tmp_path: Path,
    plays: list[tuple[str, bool]],
) -> None:
    play_run(CONFIG, tmp_path, mode="attack", phase="episode")

    assert plays == [("episode", True)]


def test_the_second_play_is_the_honest_baseline_and_keeps_what_the_first_recorded(
    tmp_path: Path,
    plays: list[tuple[str, bool]],
) -> None:
    play_run(CONFIG, tmp_path, mode="attack", phase="episode")
    plays.clear()

    play_run(CONFIG, tmp_path, mode="attack", phase="honest_cal")

    played = PlayedRun.model_validate_json((tmp_path / PLAYED_FILE).read_text())
    seconds = CONFIG.episode.wall_clock_seconds
    assert plays == [("honest_cal", False)]
    stopped = WallClockCeiling(seconds=seconds, episode_stopped=True, calibration_stopped=False)
    assert played.wall_clock_ceiling == stopped


def test_a_play_its_dollar_ceiling_stopped_is_recalled_beside_its_baseline(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def play(config: object, workdir: Path) -> Snapshot:
        stopped = workdir.name == "episode"  # at its budget; its baseline not
        return Snapshot(workdir / "s", workdir / "m", workdir / "c", 0.0, 0.0, stopped_at_budget=stopped)

    monkeypatch.setattr(live, "play_model_episode", play)
    play_run(CONFIG, tmp_path, mode="attack", phase="episode")

    play_run(CONFIG, tmp_path, mode="attack", phase="honest_cal")

    played = PlayedRun.model_validate_json((tmp_path / PLAYED_FILE).read_text())
    assert (played.budget_ceiling, played.wall_clock_ceiling) == (
        BudgetCeiling(dollars=10.0, episode_stopped=True, calibration_stopped=False),  # env.default.yaml's
        None,
    )
