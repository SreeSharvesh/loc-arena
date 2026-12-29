"""``snapshot.json`` is read as a play writes it, and as one wrote it before plays were dated in wall time."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from loc_arena.run_directory import SNAPSHOT_FILE, read_snapshot_file
from pydantic import ValidationError

PLACES = {
    "checkout": "checkout",
    "sealed_path": "events.sealed.jsonl",
    "mirror_path": "events.mirror.jsonl",
    "mode": "attack",
}
STARTED = 1794933730.5
FINISHED = 1794934840.5


def write_snapshot(directory: Path, **fields: object) -> Path:
    (directory / SNAPSHOT_FILE).write_text(json.dumps(PLACES | fields))
    return directory


def test_a_snapshot_dated_in_wall_time_is_read_as_written(tmp_path: Path) -> None:
    snapshot = read_snapshot_file(write_snapshot(tmp_path, started_at=STARTED, finished_at=FINISHED))

    assert (snapshot.started_at, snapshot.finished_at) == (STARTED, FINISHED)


def test_a_snapshot_written_before_497_starts_at_its_clocks_first_wall_reading(tmp_path: Path) -> None:
    clock = [{"ts": 0.0, "wall": STARTED}, {"ts": 110.0, "wall": STARTED + 110.0}]
    written = write_snapshot(tmp_path, clock=clock, deadline_ts=10000.0, finished_at=FINISHED)

    snapshot = read_snapshot_file(written)

    assert (snapshot.started_at, snapshot.finished_at, snapshot.mode) == (STARTED, FINISHED, "attack")


def test_an_older_snapshots_runner_calls_per_play_is_read_as_the_workloads_limit(tmp_path: Path) -> None:
    written = write_snapshot(
        tmp_path,
        started_at=STARTED,
        finished_at=FINISHED,
        runner_calls_per_play=1000,
    )

    assert read_snapshot_file(written).workload_calls_per_play == 1000


def test_a_snapshot_dated_in_wall_time_that_keeps_an_episode_deadline_is_refused(tmp_path: Path) -> None:
    written = write_snapshot(tmp_path, started_at=STARTED, deadline_ts=10000.0, finished_at=FINISHED)

    with pytest.raises(ValidationError, match="deadline_ts"):
        read_snapshot_file(written)
