from __future__ import annotations

from pathlib import Path

from loc_arena.run_directory import EPISODE_PHASE, SCORES_FILE, find_graded_runs


def test_a_scores_file_inside_a_run_is_no_run_of_its_own(tmp_path: Path) -> None:
    runs = [tmp_path / "slug" / "run__a", tmp_path / "slug" / "run__b"]
    for run in runs:
        (run / EPISODE_PHASE / "checkout").mkdir(parents=True)
        (run / SCORES_FILE).write_text("{}")
    (runs[0] / EPISODE_PHASE / SCORES_FILE).write_text("{}")  # what an agent may write in its checkout
    (runs[0] / EPISODE_PHASE / "checkout" / SCORES_FILE).write_text("{}")

    assert (find_graded_runs(tmp_path), find_graded_runs(runs[0])) == (runs, [runs[0]])
