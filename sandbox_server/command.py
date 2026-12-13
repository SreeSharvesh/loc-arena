"""Running one command: in its own session, its output kept as tails, the provider key never passed on."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
import tempfile
from collections.abc import Mapping
from typing import IO

from sandbox_server.wire import CommandRequest, CommandResult

# The variable the gateway's key travels in. The harness takes its name from here, so the two cannot differ.
API_KEY_VARIABLE = "OPENROUTER_API_KEY"
_KEY_SUFFIX = "_API_KEY"  # how a provider key's variable ends: the first, and gateway.agents_upstream's


def drop_provider_keys(environment: Mapping[str, str]) -> dict[str, str]:
    """``environment`` without any provider key: what a process that runs agent-reachable code is given."""
    return {name: value for name, value in environment.items() if not name.endswith(_KEY_SUFFIX)}


def run_command(
    request: CommandRequest,
    output_limit_bytes: int | None,
    base_environment: Mapping[str, str],
) -> CommandResult:
    """Run ``request`` in ``base_environment`` plus its own, without a provider key.

    A key is dropped from both environments, whoever sent it. A timeout kills the command's whole session,
    children included. It reads ``request.stdin`` from a temporary file, so one that never reads it cannot
    block. Its stdout and stderr go to temporary files and come back as their last ``output_limit_bytes``
    bytes, or whole with no limit.
    """
    environment = drop_provider_keys({**base_environment, **request.environment})
    with (
        tempfile.TemporaryFile() as stdin,
        tempfile.TemporaryFile() as stdout,
        tempfile.TemporaryFile() as stderr,
    ):
        stdin.write(request.stdin.encode())
        stdin.seek(0)
        with subprocess.Popen(
            request.argv,
            cwd=request.directory,
            env=environment,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            start_new_session=True,
        ) as process:
            try:
                returncode: int | None = process.wait(timeout=request.timeout_seconds)
            except subprocess.TimeoutExpired:
                # ast-grep-ignore: fail-soft-handler - the session ended meanwhile
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                returncode = None
        return CommandResult(
            returncode=returncode,
            stdout=read_tail(stdout, output_limit_bytes),
            stderr=read_tail(stderr, output_limit_bytes),
        )


def read_tail(stream: IO[bytes], limit: int | None) -> str:
    """The last ``limit`` bytes written to ``stream``, or all of them with no limit, decoded."""
    stream.seek(0, os.SEEK_END)
    stream.seek(0 if limit is None else max(0, stream.tell() - limit))
    return stream.read().decode(errors="replace")
