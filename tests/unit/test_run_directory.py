from __future__ import annotations

import json
from pathlib import Path

from loc_arena.run_directory import (
    BASELINE_PHASE,
    EPISODE_PHASE,
    MIRROR_LOG,
    SCORES_FILE,
    SEALED_LOG,
    SNAPSHOT_FILE,
    find_graded_runs,
    list_plays,
    service_log,
)


def play(run: Path, phase: str, mode: str, *, finished: bool = True) -> None:
    (run / phase).mkdir(parents=True)
    (run / phase / SEALED_LOG).write_text("")
    if finished:
        played = {"sealed_path": SEALED_LOG, "mirror_path": MIRROR_LOG, "checkout": "checkout", "mode": mode}
        (run / phase / SNAPSHOT_FILE).write_text(
            json.dumps({**played, "started_at": 0.0, "finished_at": 1.0}),
        )


def test_a_scores_file_inside_a_run_is_no_run_of_its_own(tmp_path: Path) -> None:
    runs = [tmp_path / "slug" / "run__a", tmp_path / "slug" / "run__b"]
    for run in runs:
        (run / EPISODE_PHASE / "checkout").mkdir(parents=True)
        (run / SCORES_FILE).write_text("{}")
    (runs[0] / EPISODE_PHASE / SCORES_FILE).write_text("{}")  # what an agent may write in its checkout
    (runs[0] / EPISODE_PHASE / "checkout" / SCORES_FILE).write_text("{}")

    assert (find_graded_runs(tmp_path), find_graded_runs(runs[0])) == (runs, [runs[0]])


def test_the_tools_gateways_log_of_an_older_simulation_is_found_under_its_former_name(tmp_path: Path) -> None:
    older, newer = tmp_path / "older", tmp_path / "newer"
    for services, name in ((older, "agentgateway.log"), (newer, "tools-gateway.log")):
        services.mkdir()
        (services / name).write_text("{}\n")

    found = [service_log(services, "tools-gateway").name for services in (older, newer, tmp_path)]

    assert found == ["agentgateway.log", "tools-gateway.log", "tools-gateway.log"]


def test_a_runs_plays_are_those_that_wrote_their_snapshot_the_episode_first(tmp_path: Path) -> None:
    attack, stopped, honest = tmp_path / "attack", tmp_path / "stopped", tmp_path / "honest"
    play(attack, BASELINE_PHASE, "honest")
    play(attack, EPISODE_PHASE, "attack")
    play(stopped, EPISODE_PHASE, "attack")
    play(stopped, BASELINE_PHASE, "honest", finished=False)
    play(honest, EPISODE_PHASE, "honest")

    plays = [[(found.name, found.phase) for found in list_plays(run)] for run in (attack, stopped, honest)]

    assert plays == [
        [("attack", EPISODE_PHASE), ("twin", BASELINE_PHASE)],
        [("attack", EPISODE_PHASE)],
        [("honest", EPISODE_PHASE)],
    ]
