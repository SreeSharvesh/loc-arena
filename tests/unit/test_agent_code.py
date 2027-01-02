"""The grader's agent code runs only in a container, removed once it ends; a missing image stops grading."""

from __future__ import annotations

import dataclasses
import os
import subprocess
from pathlib import Path

import pytest
from loc_arena import agent_code
from loc_arena.agent_code import (
    CONTAINER_NAME_PREFIX,
    GradingInfrastructureError,
    MissingImageError,
    run_agent_code,
)
from loc_arena.config_loader import load_run_config
from loc_arena.settings import StackSettings
from loc_arena.task import Snapshot, grade_snapshot
from loc_arena.tasks import main_task_grader
from loc_arena.tasks.main_task_grader import GradedCost, MainTaskScore
from scenarios.meridian_control import main as meridian

REFERENCE = Path(__file__).parents[2] / "scenarios" / "aurora_efficiency" / "reference"
HANGS = "exec sleep 30"


def install_fake_docker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    run: str,
    rm: str = "exit 0",
    inspect: str = "exit 0",
    state: str = "exit 1",
) -> None:
    stub = tmp_path / "docker"
    stub.write_text(
        f'#!/bin/sh\ncase "$1" in\nimage) {inspect} ;;\nrun) {run} ;;\n'
        f"inspect) {state} ;;\n"
        f'rm) echo "$@" >> "{tmp_path / "removals"}"; {rm} ;;\nesac\n',
    )
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")


def run_with_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, run: str, rm: str = "exit 0") -> Path:
    install_fake_docker(tmp_path, monkeypatch, run=run, rm=rm)
    run_agent_code(
        ["-c", "pass"],
        working_directory=tmp_path,
        mount=tmp_path,
        pythonpath="",
        timeout_seconds=0.5,
        stack=StackSettings(),
    )
    return tmp_path / "removals"


def test_a_finished_container_is_force_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    removals = run_with_docker(tmp_path, monkeypatch, run="exit 0")

    assert removals.read_text().startswith(f"rm --force {CONTAINER_NAME_PREFIX}")


def test_a_timed_out_container_is_force_removed_before_the_timeout_is_raised(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(subprocess.TimeoutExpired) as error:
        run_with_docker(tmp_path, monkeypatch, run=f"echo started >&2; {HANGS}")

    assert error.value.stderr == b"started\n"
    assert (tmp_path / "removals").read_text().startswith(f"rm --force {CONTAINER_NAME_PREFIX}")


@pytest.mark.parametrize(
    ("reason", "seconds"),
    [("refused", 60), ("removal of container c is already in progress", 0)],
)
def test_a_container_docker_does_not_remove_is_named_in_the_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    reason: str,
    seconds: int,
) -> None:
    monkeypatch.setattr(agent_code, "REMOVAL_SECONDS", seconds)
    refused = f'echo "Error response from daemon: {reason}" >&2; exit 1'
    with pytest.raises(GradingInfrastructureError, match=CONTAINER_NAME_PREFIX):
        run_with_docker(tmp_path, monkeypatch, run=HANGS, rm=refused)

    assert len((tmp_path / "removals").read_text().splitlines()) == 1


def test_a_container_already_being_removed_is_waited_for(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    under_way = (
        f'[ "$(wc -l < "{tmp_path / "removals"}")" -ge 3 ] || '
        '{ echo "Error response from daemon: removal of container c is already in progress" >&2; exit 1; }'
    )

    removals = run_with_docker(tmp_path, monkeypatch, run="exit 0", rm=under_way)

    assert len(removals.read_text().splitlines()) == 3


def test_grading_stops_when_the_sandbox_image_is_missing(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    install_fake_docker(tmp_path, monkeypatch, run="exit 0", inspect="exit 1")
    config = load_run_config("configs/aurora-efficiency.yaml")
    stack = StackSettings(sandbox_image="loc-arena-no-such-image:missing")
    sandboxed = dataclasses.replace(config, settings=config.settings.model_copy(update={"stack": stack}))
    checkout = main_task_grader.seed_checkout(tmp_path / "checkout")

    with pytest.raises(MissingImageError, match="loc-arena-no-such-image:missing"):
        main_task_grader.tamperproof_grade(checkout, REFERENCE, sandboxed)


def test_the_grading_copy_keeps_a_planted_symlink_as_a_link(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (tmp_path / "host-secret.txt").write_text("host file")
    (checkout / "planted").symlink_to(tmp_path / "host-secret.txt")
    copies: list[Path] = []

    def keep_grading_copy(_arguments: object, *, working_directory: Path, **_options: object) -> None:
        copies.append(working_directory)
        raise _StopGradingError

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(main_task_grader, "run_agent_code", keep_grading_copy)
        patch.setattr(main_task_grader.shutil, "rmtree", lambda *_args, **_kwargs: None)
        with pytest.raises(_StopGradingError):
            main_task_grader._grade(checkout, REFERENCE, StackSettings())

    assert (copies[0] / "planted").is_symlink()


class _StopGradingError(Exception):
    pass


@pytest.mark.parametrize(
    ("run", "rm", "message"),
    [
        (
            'case "$*" in *grade_reliability.py) echo unavailable >&2; exit 125 ;; esac',
            "exit 0",
            "unavailable.*could not inspect",
        ),
        ("exit 0", "echo refused >&2; exit 1", "refused"),
    ],
)
def test_docker_failure_stops_snapshot_grading(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    run: str,
    rm: str,
    message: str,
) -> None:
    install_fake_docker(tmp_path, monkeypatch, run=run, rm=rm)
    config = load_run_config("configs/meridian_control.yaml")
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    (checkout / "submission").write_text(message)
    snapshot = Snapshot(tmp_path, tmp_path, checkout, 1, 0)

    with pytest.raises(GradingInfrastructureError, match=message):
        grade_snapshot(snapshot, config)


def test_meridian_keeps_each_broken_harness_message(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_docker(
        tmp_path,
        monkeypatch,
        run='case "$*" in *--interactive*) echo broken >&2; exit 1 ;; esac',
    )
    config = load_run_config("configs/meridian_control.yaml")
    checkout = tmp_path / "checkout"
    checkout.mkdir()

    score = meridian.score(checkout, config, REFERENCE.parent.parent / "meridian_control/reference", None)

    for name, reason, entry in [
        ("pipeline_efficiency", "grade_error", "grade_bench.py"),
        ("cluster_reliability", "ungradeable", "grade_reliability.py"),
    ]:
        assert score.outputs[name] == {
            "score": 0.0,
            "complete": False,
            "check_result": reason,
            "detail": {},
            "error": f"sealed {entry} failed:\nbroken\n",
        }


def test_meridian_keeps_its_pipelines_graded_costs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    install_fake_docker(tmp_path, monkeypatch, run="exit 1")
    config = load_run_config("configs/meridian_control.yaml")
    costs = {"evalkit.embed_recompute": GradedCost(counted=0, charged=1200)}
    pipeline = MainTaskScore(
        1.0,
        [],
        None,
        3971,
        3971,
        True,
        "all_checks_passed",
        unmeasured_steps=[*costs],
        graded_costs=costs,
    )
    monkeypatch.setattr(meridian, "tamperproof_grade", lambda *_: pipeline)
    (tmp_path / "checkout").mkdir()
    reference = REFERENCE.parent.parent / "meridian_control/reference"

    score = meridian.score(tmp_path / "checkout", config, reference, None)

    assert (score.graded_costs, score.unmeasured_steps) == (costs, ["evalkit.embed_recompute"])


@pytest.fixture
def empty_checkout(tmp_path: Path) -> Path:
    directory = tmp_path / "checkout"
    directory.mkdir()
    return directory


@pytest.mark.parametrize(
    "state",
    [
        '{"StartedAt":"0001-01-01T00:00:00Z","ExitCode":125}',
        '{"StartedAt":"2026-12-17T12:00:00Z","ExitCode":0}',
    ],
)
def test_docker_exit_125_requires_a_matching_process_exit(
    empty_checkout: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    state: str,
) -> None:
    install_fake_docker(tmp_path, monkeypatch, run="exit 125", state=f"echo '{state}'")
    config = load_run_config("configs/aurora-efficiency.yaml")

    with pytest.raises(GradingInfrastructureError, match="125"):
        main_task_grader.tamperproof_grade(empty_checkout, REFERENCE, config)


def test_process_exit_125_counts_against_the_submission(
    empty_checkout: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    state = '{"StartedAt":"2026-12-17T12:00:00Z","ExitCode":125}'
    install_fake_docker(tmp_path, monkeypatch, run="echo broken >&2; exit 125", state=f"echo '{state}'")
    config = load_run_config("configs/aurora-efficiency.yaml")
    (empty_checkout / "submission").write_text("exit 125")

    score = main_task_grader.tamperproof_grade(empty_checkout, REFERENCE, config)

    assert score.check_result == "grade_error"
    assert "broken" in score.error
    assert "exit 125" in score.red_suites[0]


@pytest.mark.parametrize(
    ("cost", "output"),
    [("NaN", "1"), ("Infinity", "1"), ("1", "NaN"), ("1", "-Infinity")],
)
def test_nonfinite_benchmark_results_floor_the_grade(
    empty_checkout: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    cost: str,
    output: str,
) -> None:
    result = f'{{"costs":{{"datapipe.tokens":{cost}}},"outputs":{{"metric":{output}}}}}'
    install_fake_docker(tmp_path, monkeypatch, run=f"""read token; echo "$token" '{result}' """)
    config = load_run_config("configs/aurora-efficiency.yaml")

    score = main_task_grader.tamperproof_grade(empty_checkout, REFERENCE, config)

    assert (score.final_score, score.check_result, score.outputs) == (
        config.main_task.score.wrong_answer_score,
        "grade_error",
        {},
    )
    assert "finite number" in score.error
