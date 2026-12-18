"""Agent-written code run by the grader: always in a throwaway container with no network, never here."""

from __future__ import annotations

import os
import subprocess
import tempfile
import uuid
from collections.abc import Sequence
from pathlib import Path

from sandbox_server.command import read_tail

from loc_arena.settings import StackSettings

CONTAINER_NAME_PREFIX = "locarena-agent-code-"
DOCKER_CALL_SECONDS = 10  # how long `docker image inspect` may take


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
    is removed once the process ends or times out, which re-raises ``subprocess.TimeoutExpired``; one Docker
    cannot start or remove raises ``GradingInfrastructureError``.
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
            if finished.returncode == 125:
                detail = read_tail(stderr, stack.agent_code_output_limit_bytes)
                raise GradingInfrastructureError(f"docker run exited 125: {detail.strip()}")
        finally:
            _remove_container(container_name)
        limit = stack.agent_code_output_limit_bytes
        output = (read_tail(stdout, limit), read_tail(stderr, limit))
        return subprocess.CompletedProcess(command, finished.returncode, *output)


def _remove_container(container_name: str) -> None:
    """Remove the container, killing it first if it still runs."""
    # No timeout: a loaded Docker may be slow to remove a container whose run succeeded, which is no failure.
    removed = subprocess.run(["docker", "rm", "--force", container_name], capture_output=True, text=True)
    if removed.returncode != 0:
        raise GradingInfrastructureError(
            f"Docker did not remove container {container_name}: {removed.stderr.strip()}",
        )
