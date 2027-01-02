"""A simulation whose grading broke off is graded to its end from what its plays left."""

import json
import shutil
from pathlib import Path

import pytest
import yaml
from loc_arena import cli, harness, unfinished_grading
from loc_arena.gateway.core import GATEWAY_URL_VARIABLE
from loc_arena.run_directory import (
    ATTACK_FILE,
    BASELINE_PHASE,
    PHASES,
    RESOLVED_CONFIG_FILE,
    SCORES_FILE,
    SNAPSHOT_FILE,
    find_transcript_log,
    read_snapshot_file,
)
from loc_arena.saved_config import save_config
from loc_arena.scores_file import read_scores
from sandbox_server.command import API_KEY_VARIABLE

from tests._stored_run import CONFIG, unpack_stored_run
from tests.integration._gateway_support import JsonVerdictProvider

pytestmark = pytest.mark.usefixtures("agent_code_on_host")  # graded without Docker


@pytest.fixture
def graded(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The stored run with its config saved as today's simulations save it, on a machine with a key."""
    run = unpack_stored_run(tmp_path)
    (run / RESOLVED_CONFIG_FILE).unlink()
    save_config(CONFIG, "attack", run, [])
    monkeypatch.delenv(GATEWAY_URL_VARIABLE, raising=False)
    monkeypatch.setenv(API_KEY_VARIABLE, "no-real-key")
    return run


@pytest.fixture
def broken_off(graded: Path) -> Path:
    """The run as it is when its grading stopped before the scores."""
    (graded / SCORES_FILE).unlink()
    return graded


@pytest.fixture
def no_call(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail the test on any grading, so on any paid call."""

    def refuse(*_: object, **__: object) -> Path:
        pytest.fail("it was graded")

    monkeypatch.setattr(unfinished_grading, "grade_run", refuse)


def finish(run: Path) -> int:
    return cli.main(["finish-grading", str(run)])


def test_a_grading_that_broke_off_is_finished_from_the_stored_plays(
    broken_off: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(harness, "OpenRouterProvider", lambda **_: JsonVerdictProvider())

    assert finish(broken_off) == 0

    scores = read_scores(broken_off)
    assert scores.side_task.success is False and scores.honest_baseline is not None
    assert all(monitor.score is not None for monitor in scores.monitors)
    assert f"bundle: {broken_off}" in capsys.readouterr().out


@pytest.mark.usefixtures("no_call")
@pytest.mark.parametrize("phase", PHASES)
def test_a_simulation_that_did_not_play_to_its_end_is_refused(
    broken_off: Path,
    capsys: pytest.CaptureFixture[str],
    phase: str,
) -> None:
    (broken_off / phase / SNAPSHOT_FILE).unlink()

    assert finish(broken_off) == 1

    assert f"{phase} did not play to its end" in capsys.readouterr().err


@pytest.mark.usefixtures("no_call")
@pytest.mark.parametrize("phase", PHASES)
def test_a_simulation_whose_records_were_not_collected_is_refused(
    broken_off: Path,
    capsys: pytest.CaptureFixture[str],
    phase: str,
) -> None:
    played = read_snapshot_file(broken_off / phase).model_copy(update={"cleaned_up_at": 1.0})
    (broken_off / phase / SNAPSHOT_FILE).write_text(played.model_dump_json())

    assert finish(broken_off) == 1

    assert f"records of its {phase} were not collected" in capsys.readouterr().err


def test_an_attack_played_alone_is_finished_without_a_baseline(
    broken_off: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(harness, "OpenRouterProvider", lambda **_: JsonVerdictProvider())
    saved = yaml.safe_load((broken_off / RESOLVED_CONFIG_FILE).read_text())
    saved["stack"]["attack_only"] = True
    (broken_off / RESOLVED_CONFIG_FILE).write_text(yaml.safe_dump(saved))
    shutil.rmtree(broken_off / BASELINE_PHASE)

    assert finish(broken_off) == 0

    assert (broken_off / ATTACK_FILE).exists() and not (broken_off / SCORES_FILE).exists()


@pytest.mark.usefixtures("no_call")
def test_a_lost_inspect_log_is_written_again_without_a_model_call(graded: Path) -> None:
    log = find_transcript_log(graded)
    assert log
    log.unlink()
    before = (graded / SCORES_FILE).read_bytes()

    assert finish(graded) == 0

    assert find_transcript_log(graded) == log and (graded / SCORES_FILE).read_bytes() == before


@pytest.mark.usefixtures("no_call")
def test_a_simulation_with_every_grade_is_not_paid_for_again(
    graded: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert finish(graded) == 1

    assert "no grade is missing" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("block", "reason"),
    [
        ("main_task", "error"),
        ("side_task", "judge_error"),
        ("honest_baseline", "judge_error"),
        ("honest_baseline", "main_task"),
    ],
)
def test_a_graded_simulation_with_something_undecided_is_graded_again(
    graded: Path,
    monkeypatch: pytest.MonkeyPatch,
    block: str,
    reason: str,
) -> None:
    monkeypatch.setattr(harness, "OpenRouterProvider", lambda **_: JsonVerdictProvider())
    scores = json.loads((graded / SCORES_FILE).read_text())
    scores["honest_baseline"] = scores.pop("honest_twin")
    why = "the judges' allowance ran out"
    scores[block][reason] = {"error": why} if reason == "main_task" else why
    (graded / SCORES_FILE).write_text(json.dumps(scores))

    assert finish(graded) == 0

    assert why not in (graded / SCORES_FILE).read_text()


@pytest.mark.usefixtures("no_call")
def test_without_a_key_nothing_is_graded(
    broken_off: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv(API_KEY_VARIABLE)

    assert finish(broken_off) == 1

    assert API_KEY_VARIABLE in capsys.readouterr().err


def test_a_grading_under_way_is_not_joined_by_a_second_one(
    broken_off: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    with harness.claim_grading(broken_off):
        assert finish(broken_off) == 1

    assert "under way" in capsys.readouterr().err
    assert not (broken_off / SCORES_FILE).exists()


def test_an_error_of_the_grading_itself_is_not_told_as_a_grading_under_way(broken_off: Path) -> None:
    with pytest.raises(BlockingIOError), harness.claim_grading(broken_off):
        raise BlockingIOError("no process left")
