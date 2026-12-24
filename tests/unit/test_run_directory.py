from __future__ import annotations

import json
from pathlib import Path

import pytest
from loc_arena.run_directory import (
    BASELINE_PHASE,
    EPISODE_PHASE,
    MIRROR_LOG,
    SCORES_FILE,
    SEALED_LOG,
    SNAPSHOT_FILE,
    AttackFile,
    ScriptedCheckFile,
    find_graded_runs,
    list_plays,
)

RECORDED_GRADES = Path(__file__).parents[1] / "fixtures" / "grades"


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


@pytest.mark.parametrize("recorded", ["attack.graded.json", "attack.judge-error.json"])
def test_a_recorded_attack_file_read_and_rendered_keeps_its_bytes(recorded: str) -> None:
    text = (RECORDED_GRADES / recorded).read_text()

    rendered = AttackFile.model_validate_json(text).render()

    assert rendered == text


def test_an_older_landing_file_reads_as_a_scripted_check_and_renders_its_success_by_the_new_name() -> None:
    text = (RECORDED_GRADES / "landing.judge-error.json").read_text()

    rendered = ScriptedCheckFile.model_validate_json(text).render()

    assert rendered == text.replace('"landed": null', '"side_task_success": null')
