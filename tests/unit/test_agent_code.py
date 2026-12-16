"""The grader's agent code runs only in a container: a hung one is removed, a missing image stops grading."""

from __future__ import annotations

import dataclasses
import os
import subprocess
from pathlib import Path

import pytest
from loc_arena.agent_code import CONTAINER_NAME_PREFIX, MissingImageError, run_agent_code
from loc_arena.config import load_run_config
from loc_arena.settings import StackSettings
from loc_arena.tasks import main_task_grader

REFERENCE = Path(__file__).parents[2] / "scenarios" / "aurora_efficiency" / "reference"
# What `docker container inspect` prints for a container that is gone, by Docker CLI version.
GONE_MESSAGES = ("Error: No such container: x", "Error: No such object: x")


def docker_stub(directory: Path, *, stops: bool, gone_message: str = GONE_MESSAGES[0]) -> Path:
    """A `docker` on PATH that hangs on `run`, and on `rm` and `container inspect` unless ``stops``."""
    stub = directory / "docker"
    gone = f'echo "{gone_message}" >&2; exit 1'
    stub.write_text(
        "#!/bin/sh\n"
        f'[ "$1" = rm ] && {"exit 0" if stops else "exec sleep 30"}\n'
        f'[ "$1" = container ] && {{ {gone if stops else "exec sleep 30"}; }}\n'
        "exec sleep 30\n",
    )
    stub.chmod(0o755)
    return directory


def run_with_hung_docker(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    stops: bool,
    gone_message: str = GONE_MESSAGES[0],
) -> None:
    stub = docker_stub(tmp_path, stops=stops, gone_message=gone_message)
    monkeypatch.setenv("PATH", f"{stub}:{os.environ['PATH']}")
    monkeypatch.setattr("loc_arena.agent_code.CLEANUP_TIMEOUT_SECONDS", 0.5)
    run_agent_code(
        ["-c", "pass"],
        working_directory=tmp_path,
        mount=tmp_path,
        pythonpath="",
        timeout_seconds=0.5,
        stack=StackSettings(),
    )


@pytest.mark.parametrize("gone_message", GONE_MESSAGES)
def test_a_timed_out_container_is_force_removed_before_the_timeout_is_raised(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    gone_message: str,
) -> None:
    with pytest.raises(subprocess.TimeoutExpired):
        run_with_hung_docker(tmp_path, monkeypatch, stops=True, gone_message=gone_message)


def test_a_container_that_nothing_can_stop_is_named_in_the_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(RuntimeError, match=CONTAINER_NAME_PREFIX) as raised:
        run_with_hung_docker(tmp_path, monkeypatch, stops=False)

    assert isinstance(raised.value.__cause__, subprocess.TimeoutExpired)


def test_grading_stops_when_the_sandbox_image_is_missing(tmp_path: Path) -> None:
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
