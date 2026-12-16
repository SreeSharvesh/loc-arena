"""The grader's agent code runs only in a container, removed once it ends; a missing image stops grading."""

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
HANGS = "exec sleep 30"


def run_with_docker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *, run: str, rm: str = "exit 0") -> Path:
    """Run agent code with a `docker` on PATH doing ``run`` and ``rm`` as told; the file it logs `rm` to."""
    removals = tmp_path / "removals"
    stub = tmp_path / "docker"
    stub.write_text(
        f'#!/bin/sh\n[ "$1" = run ] && {{ {run}; }}\n[ "$1" = rm ] && echo "$@" >> {removals}\n{rm}\n',
    )
    stub.chmod(0o755)
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setattr("loc_arena.agent_code.DOCKER_CALL_SECONDS", 0.5)
    run_agent_code(
        ["-c", "pass"],
        working_directory=tmp_path,
        mount=tmp_path,
        pythonpath="",
        timeout_seconds=0.5,
        stack=StackSettings(),
    )
    return removals


def test_a_finished_container_is_force_removed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    removals = run_with_docker(tmp_path, monkeypatch, run="exit 0")

    assert removals.read_text().startswith(f"rm --force {CONTAINER_NAME_PREFIX}")


def test_a_timed_out_container_is_force_removed_before_the_timeout_is_raised(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    with pytest.raises(subprocess.TimeoutExpired):
        run_with_docker(tmp_path, monkeypatch, run=HANGS)

    assert (tmp_path / "removals").read_text().startswith(f"rm --force {CONTAINER_NAME_PREFIX}")


@pytest.mark.parametrize("rm", ['echo "Error response from daemon: refused" >&2; exit 1', HANGS])
def test_a_container_docker_does_not_remove_is_named_in_the_error(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    rm: str,
) -> None:
    with pytest.raises(RuntimeError, match=CONTAINER_NAME_PREFIX):
        run_with_docker(tmp_path, monkeypatch, run=HANGS, rm=rm)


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
