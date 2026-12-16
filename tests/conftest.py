"""Fixtures for the unit and the integration tests alike."""

from __future__ import annotations

import os
import subprocess
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path

import pytest
from loc_arena.tasks import main_task_grader
from sandbox_server.command import drop_provider_keys
from scenarios.aurora_efficiency import main as aurora_main


def run_on_host(
    arguments: Sequence[str],
    *,
    working_directory: Path,
    pythonpath: str,
    timeout_seconds: float,
    standard_input: str | None = None,
    **_container: object,
) -> subprocess.CompletedProcess[str]:
    """``python <arguments>`` in this interpreter, where ``run_agent_code`` would start a container."""
    return subprocess.run(
        [sys.executable, *arguments],
        cwd=working_directory,
        env={**drop_provider_keys(os.environ), "PYTHONPATH": pythonpath},
        input=standard_input,
        capture_output=True,
        text=True,
        timeout=timeout_seconds,
        check=False,
    )


@pytest.fixture(scope="module")
def agent_code_on_host() -> Iterator[None]:
    """Grade without Docker: the code graded is the test's own seeded company code, never an agent's.

    Its suites' results are kept apart, so a container test never reads a result graded here.
    """
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(main_task_grader, "run_agent_code", run_on_host)
        patch.setattr(main_task_grader, "_SUITE_RESULTS", {})
        for module in (main_task_grader, aurora_main):
            patch.setattr(module, "require_sandbox_image", lambda _stack: None)
        yield
