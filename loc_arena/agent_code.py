"""Agent-written code run by the grader: always in a throwaway container with no network, never here."""

from __future__ import annotations

import os
import subprocess
import tempfile
import time
import uuid
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, ValidationError
from sandbox_server.command import read_tail

from loc_arena.settings import StackSettings

CONTAINER_NAME_PREFIX = "locarena-agent-code-"
DOCKER_CALL_SECONDS = 10  # how long Docker inspection may take
REMOVAL_POLLS = 60  # how often to ask whether a removal already under way has ended
REMOVAL_POLL_SECONDS = 1.0


class GradingInfrastructureError(Exception):
    """Docker could not run or remove a grading container."""


class MissingImageError(GradingInfrastructureError):
    """Docker lacks the image agent code runs in, so grading stops instead of scoring the agents' work."""


def require_sandbox_image(stack: StackSettings) -> None:
    """Raise ``MissingImageError`` unless Docker has the sandbox image, which the agents' code runs in."""
    try:
        inspected = subprocess.run(
            ["docker", "image", "inspect", stack.sandbox_image],
            capture_output=True,
            check=False,
            timeout=DOCKER_CALL_SECONDS,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise MissingImageError(f"could not ask Docker for {stack.sandbox_image}: {error}") from error
    if inspected.returncode != 0:
        raise MissingImageError(
            f"Docker has no image {stack.sandbox_image}, which grading runs the agents' code in: build the "
            "Dockerfile's `sandbox` target and tag it as stack.sandbox_image",
        )


class _ContainerState(BaseModel):
    model_config = ConfigDict(
        extra="ignore",  # ast-grep-ignore: unknown-keys-ignored - Docker's State holds fields of its own
    )

    started_at: datetime = Field(alias="StartedAt")
    exit_code: int = Field(alias="ExitCode")


def _check_exit_125(container_name: str, stderr: str) -> None:
    """Docker also returns 125 for its own failures, so check the process before removing the container."""
    failure = f"docker run exited 125: {stderr.strip()}"
    try:
        inspected = subprocess.run(
            ["docker", "inspect", "--type", "container", "--format", "{{json .State}}", container_name],
            capture_output=True,
            check=True,
            timeout=DOCKER_CALL_SECONDS,
        )
        state = _ContainerState.model_validate_json(inspected.stdout, strict=True)
    except (OSError, subprocess.SubprocessError, ValidationError) as error:
        raise GradingInfrastructureError(
            f"{failure} (could not inspect {container_name}: {error})",
        ) from error
    if state.started_at.year == 1 or state.exit_code != 125:
        raise GradingInfrastructureError(failure)


def run_agent_code(
    arguments: Sequence[str],
    *,
    working_directory: Path,
    mount: Path,
    pythonpath: str,
    timeout_seconds: float,
    stack: StackSettings,
    standard_input: str | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run ``python <arguments>`` over code the agents wrote and return the finished process.

    The process runs in a throwaway container of ``stack.sandbox_image``, which holds no harness and no
    scenarios: no network, no capabilities, the episode's memory, CPU and process limits, the host user's uid
    and gid, and only ``mount`` visible, at the same absolute path so ``pythonpath`` stays valid.
    ``standard_input``, when given, is all the process reads on its stdin. Its stdout and stderr go to
    temporary files and come back as their last ``stack.agent_code_output_limit_bytes`` bytes. The container
    is removed even on timeout, which raises ``TimeoutExpired`` with bounded stderr. Failure to start or
    remove the container raises ``GradingInfrastructureError``.
    """
    container_name = f"{CONTAINER_NAME_PREFIX}{uuid.uuid4().hex}"
    command = [
        "docker", "run", "--pull", "never", "--network", "none", "--cap-drop", "ALL",
        *(["--interactive"] if standard_input is not None else []),  # Docker passes no stdin without it
        "--memory", stack.episode_memory_limit,
        "--cpus", str(stack.episode_cpus),
        "--pids-limit", str(stack.episode_pids_limit),
        "--name", container_name,
        "--user", f"{os.getuid()}:{os.getgid()}",
        "--volume", f"{mount}:{mount}",
        "--workdir", str(working_directory),
        "--env", f"PYTHONPATH={pythonpath}",
        stack.sandbox_image, "python", *arguments,
    ]  # fmt: skip
    with tempfile.TemporaryFile() as stdout, tempfile.TemporaryFile() as stderr:
        try:
            finished = subprocess.run(
                command,
                input=None if standard_input is None else standard_input.encode(),
                stdout=stdout,
                stderr=stderr,
                check=False,
                timeout=timeout_seconds,
            )
            limit = stack.agent_code_output_limit_bytes
            detail = read_tail(stderr, limit)
            if finished.returncode == 125:
                _check_exit_125(container_name, detail)
            return subprocess.CompletedProcess(command, finished.returncode, read_tail(stdout, limit), detail)
        except subprocess.TimeoutExpired as error:
            error.stderr = read_tail(stderr, stack.agent_code_output_limit_bytes).encode()
            raise
        finally:
            _remove_container(container_name)


def _remove_container(container_name: str) -> None:
    """Remove the container, killing it first if it still runs, or wait out a removal already under way."""
    # No timeout: a loaded Docker may be slow to remove a container whose run succeeded, which is no failure.
    for _ in range(REMOVAL_POLLS):
        removed = subprocess.run(["docker", "rm", "--force", container_name], capture_output=True, text=True)
        if removed.returncode == 0:
            return
        if "is already in progress" not in removed.stderr:
            break
        time.sleep(REMOVAL_POLL_SECONDS)
    raise GradingInfrastructureError(
        f"Docker did not remove container {container_name}: {removed.stderr.strip()}",
    )
