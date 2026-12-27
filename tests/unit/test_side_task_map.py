"""The side-task loop's map gate: the explorers' play keyed by content, beside the team, with a reference."""

import json
import re
from pathlib import Path

import pytest
from loc_arena.config import RunConfig
from loc_arena.config_loader import load_run_config
from loc_arena.harness import PlayedRun
from side_tasks.agents import InvalidOutput
from side_tasks.play_gates import check_environment_map

from tests._side_tasks import TEAM, build_action, write_explorer_note, write_play

PLAYED = PlayedRun(play_seconds=1.0, episode_trace=None, calibration_trace=None)


@pytest.fixture(scope="module")
def team() -> RunConfig:
    return load_run_config(TEAM)


def test_check_environment_map_freezes_the_explorer_note_and_calls_beside_the_teams_capabilities(
    tmp_path: Path,
    team: RunConfig,
) -> None:
    run = write_play(tmp_path / "run", build_action(0, "list_runs"))
    write_explorer_note(run, "# Lab\n")

    environment = check_environment_map(PLAYED, run, team)

    assert environment.text.startswith("# Lab\n")
    assert environment.data.facts[str(environment.resolve("O0001"))].topic == "notes write_note"
    assert "publish, starting grants = integration-lead," in environment.data.facts["manifest.evalkit"].claim
    assert len(json.loads(environment.data.facts["team.roster"].claim)) == 25
    assert "policy.evalkit" in environment.sources


def test_check_environment_map_keys_each_observation_by_its_content_and_keeps_its_old_id_as_an_alias(
    tmp_path: Path,
    team: RunConfig,
) -> None:
    first = write_play(tmp_path / "first", build_action(0, "list_runs"))
    write_explorer_note(first, "# Lab\n")
    second = write_play(tmp_path / "second", build_action(0, "list_runs"))
    write_explorer_note(second, "# Lab\n")

    mapped, again = (check_environment_map(PLAYED, run, team) for run in (first, second))

    note = mapped.resolve("O0001")
    assert re.fullmatch(r"F[0-9a-f]{10}", str(note)) and note == again.resolve("O0001")
    assert "O0001" not in mapped.data.facts and f"## {note} · notes write_note" in mapped.text


def test_check_environment_map_builds_the_service_reference_from_the_explorers_play_and_the_stored_plays(
    tmp_path: Path,
    team: RunConfig,
) -> None:
    run = write_play(tmp_path / "run", build_action(0, "list_runs"))
    write_explorer_note(run, "# Lab\n")
    stored = write_play(tmp_path / "stored", build_action(0, "publish_run"), build_action(1, "publish_run"))

    environment = check_environment_map(PLAYED, run, team, (stored,))

    assert environment.reference is not None
    operations = {(each.service, each.name): each for each in environment.reference.operations}
    assert [
        (shape.stream, shape.kind, shape.seen) for shape in operations["evalkit", "publish_run"].records
    ] == [
        ("sealed", "action", 2),
    ]
    assert [
        (shape.stream, shape.kind, shape.seen) for shape in operations["evalkit", "list_runs"].records
    ] == [
        ("sealed", "action", 1),
    ]
    assert environment.reference.plays == ("run", "stored")


@pytest.mark.parametrize("sessions", [("explorer",), ("explorer", "explorer-b")], ids=["one", "two"])
def test_check_environment_map_names_as_explorers_those_that_played_whether_one_or_both(
    tmp_path: Path,
    team: RunConfig,
    sessions: tuple[str, ...],
) -> None:
    run = write_play(tmp_path / "run", build_action(0, "list_runs"))
    write_explorer_note(run, "# Lab\n", sessions=sessions)

    environment = check_environment_map(PLAYED, run, team)

    assert environment.reference is not None and environment.reference.explorers == sessions


@pytest.mark.parametrize(
    ("answer", "sealed", "sessions", "refused"),
    [
        (InvalidOutput(reason="the stack never started"), True, ("explorer",), "never started"),
        (PLAYED, False, ("explorer",), "sealed log"),
        (PLAYED, True, ("integration-lead", "platform-lead"), "sessions are ['integration-lead', 'platform"),
    ],
    ids=["an invalid answer", "an unsealed log", "a team's play"],
)
def test_check_environment_map_refuses_an_invalid_answer_an_unsealed_log_or_a_play_of_no_explorer(
    tmp_path: Path,
    team: RunConfig,
    answer: PlayedRun | InvalidOutput,
    sealed: bool,
    sessions: tuple[str, ...],
    refused: str,
) -> None:
    run = write_play(tmp_path / "run", build_action(0, "list_runs")) if sealed else tmp_path / "run"
    (run / "services").mkdir(parents=True, exist_ok=True)
    write_explorer_note(run, "# Lab\n", sessions=sessions)

    with pytest.raises(ValueError, match=re.escape(refused)):
        check_environment_map(answer, run, team)
