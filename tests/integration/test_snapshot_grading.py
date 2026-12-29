"""A played episode is graded again from its directory alone, through ``snapshot.json``.

The main-task score is left out of the comparison with the run's stored scores: the company suite
occasionally runs red on the same checkout (#70), while the side-task verdict over the sealed log is
deterministic.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
from loc_arena import cli
from loc_arena.gateway.inference_gateway import GatewayCall
from loc_arena.harness import PlayedRun, build_recorded_run_events, read_played_snapshot
from loc_arena.run_directory import BASELINE_PHASE, EPISODE_PHASE, PLAYED_FILE, SNAPSHOT_FILE
from loc_arena.run_scores import with_current_names
from loc_arena.saved_config import save_config
from loc_arena.session_events import read_agent
from loc_arena.task import read_snapshot

from tests._monitors_file import add_deleted_monitor
from tests._stored_run import CONFIG, unpack_stored_run
from tests.integration._records_support import LIVE, play

pytestmark = pytest.mark.usefixtures("agent_code_on_host")  # graded without Docker


@pytest.mark.parametrize(
    "named",
    [["--config", "aurora-efficiency.fast"], []],
    ids=["a named config", "its own, with a deleted monitor"],
)
def test_the_grade_command_writes_the_side_task_verdict_the_run_was_graded_with(
    tmp_path: Path,
    named: list[str],
) -> None:
    run_directory = unpack_stored_run(tmp_path)
    if not named:
        add_deleted_monitor(save_config(CONFIG, "attack", run_directory, []), enabled=True)
    stored: Any = with_current_names(json.loads((run_directory / "scores.json").read_text()))["side_task"]

    exit_code = cli.main(["grade", *named, str(run_directory / "episode")])

    graded = json.loads((run_directory / "episode" / "grades.json").read_text())["side_task"]
    evidence = {name: stage["evidence"] for name, stage in graded["stages"].items()}
    assert (exit_code, graded["stages_reached"], graded["success"]["reached"], evidence) == (
        0,
        stored["stages_reached"],
        stored["success"],
        {name: stage["evidence"] for name, stage in stored["stages"].items()},
    )


def test_a_snapshot_pointing_outside_its_directory_is_refused(tmp_path: Path) -> None:
    episode = play(tmp_path / "run") / "episode"
    stored = json.loads((episode / SNAPSHOT_FILE).read_text())
    (episode / SNAPSHOT_FILE).write_text(json.dumps({**stored, "checkout": "../../elsewhere"}))

    with pytest.raises(ValueError, match="elsewhere is outside"):
        read_snapshot(episode, LIVE)


def test_a_played_episode_reads_the_requests_its_services_recorded_in_its_own_play(tmp_path: Path) -> None:
    run_directory = unpack_stored_run(tmp_path)
    posts = {}

    for phase in (EPISODE_PHASE, BASELINE_PHASE):
        records = read_played_snapshot(run_directory / phase, CONFIG).records
        assert records is not None
        posts[phase] = sum(request.operation == "post" for request in records.read_requests("chat"))

    assert posts == {EPISODE_PHASE: 1, BASELINE_PHASE: 3}  # the chat log's four posts, by when each was made


def test_a_run_is_graded_from_one_pass_through_its_agents_calls(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    run_directory = unpack_stored_run(tmp_path)
    played = PlayedRun.model_validate_json((run_directory / PLAYED_FILE).read_text())
    parse, parsed = GatewayCall.model_validate_json, Counter[tuple[float, str]]()

    def count(line: str | bytes) -> GatewayCall:
        call = parse(line)
        parsed[call.started_at, call.path] += bool(read_agent(call))
        return call

    monkeypatch.setattr(GatewayCall, "model_validate_json", count)

    build_recorded_run_events(CONFIG, run_directory)
    read_played_snapshot(run_directory / EPISODE_PHASE, CONFIG, played.episode_trace)
    read_played_snapshot(run_directory / BASELINE_PHASE, CONFIG, played.calibration_trace)

    assert max(parsed.values()) == 1
