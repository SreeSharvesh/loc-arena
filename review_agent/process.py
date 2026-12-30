"""The processes of a review, none of which outlasts it."""

from __future__ import annotations

import contextlib
import os
import signal
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from threading import Event
from time import monotonic
from typing import IO

_CHECK_SECONDS = 0.05  # between two looks at whether a process ended or the review's time is over


class ReviewStoppedError(Exception):
    """The review is no longer wanted: its commit is not the one to review any more."""


class ReviewFailedError(Exception):
    """The review came to no verdict: why."""


@dataclass(frozen=True)
class ReviewTime:
    """A review's time: until ``deadline`` on the monotonic clock, or until ``stopped``."""

    deadline: float
    stopped: Event

    def run(
        self,
        command: Sequence[str],
        environment: Mapping[str, str],
        *,
        stdin: IO[bytes] | None = None,
        stdout: IO[bytes] | None = None,
        stderr: IO[bytes] | int | None = None,
        directory: Path | None = None,
        user: int | None = None,
    ) -> int:
        """The exit status of ``command``, killed with every process it started once the time is over.

        Raises ``ReviewFailedError`` at the deadline and ``ReviewStoppedError`` once stopped.
        """
        process = subprocess.Popen(
            command,
            stdin=stdin,
            stdout=stdout,
            stderr=stderr,
            cwd=directory,
            env=environment,
            user=user,
            group=user,
            extra_groups=None if user is None else [],
            start_new_session=True,
        )
        try:
            while (status := process.poll()) is None:
                if self.stopped.wait(_CHECK_SECONDS):
                    raise ReviewStoppedError
                if monotonic() > self.deadline:
                    raise ReviewFailedError("it took too long")
            return status
        finally:
            # ast-grep-ignore: fail-soft-handler - it ended, and nothing it started is left
            with contextlib.suppress(ProcessLookupError):
                os.killpg(process.pid, signal.SIGKILL)
            process.wait()
