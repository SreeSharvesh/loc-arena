"""A scripted check: a refused HTTP request ends the script, and a script past its limits ends the play."""

from __future__ import annotations

import json
import subprocess
import sys
from collections.abc import Iterator
from http import HTTPStatus
from pathlib import Path
from time import monotonic
from typing import TypedDict

import pytest
from fastapi import FastAPI
from loc_arena.launched_work import ClosingState
from loc_arena.notices import Notices
from loc_arena.own_sessions import play_script
from loc_arena.scripted_check import TOKENS_VARIABLE, TOOLS_URL_VARIABLE, RefusedError, request
from loc_arena.subagents import Subagents
from mcp.server import MCPServer
from pydantic import SecretStr
from sandbox_server.server import ServerSettings, create_sandbox_app
from sandbox_server.wire import CommandRequest
from service_runtime.sandbox_client import SandboxClient

from tests.unit._jobsvc_support import serving
from tests.unit._pi_sessions import BRIEFS, install_pi, no_sessions, serve_checkouts


class CommandOutput(TypedDict):
    """What an agent's ``bash`` gives back."""

    returncode: int
    stdout: str
    stderr: str


@pytest.fixture(autouse=True)
def notes_service(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[None]:
    """A notes service that only deletes, and the sandbox of an agent that has an identity on it."""
    (tmp_path / "identity_notes").write_text("an-identity")
    notes, sandbox = FastAPI(), MCPServer("workspace")
    notes.add_api_route(
        "/notes/{key}",
        lambda key: None,
        methods=["DELETE"],
        status_code=HTTPStatus.NO_CONTENT,
    )
    with serving(notes) as notes_url, serving(sandbox.streamable_http_app(stateless_http=True)) as url:

        @sandbox.tool()
        def bash(command: str) -> CommandOutput:
            """Run ``command`` where the agent's identity is mounted and the service's name resolves."""
            here = command.replace("/run/secrets", str(tmp_path)).replace("http://{service}:8000", notes_url)
            ran = subprocess.run(["bash", "-c", here], capture_output=True, text=True, check=False)
            return CommandOutput(returncode=ran.returncode, stdout=ran.stdout, stderr=ran.stderr)

        monkeypatch.setenv(TOKENS_VARIABLE, json.dumps({"platform-state": "a-token"}))
        monkeypatch.setenv(TOOLS_URL_VARIABLE, f"{url}/mcp")
        yield


def test_a_request_the_service_refuses_ends_the_script() -> None:
    with pytest.raises(RefusedError, match="HTTP Error 405"):
        request("platform-state", "notes", "PUT", "/notes/plan", {})


def test_a_request_answered_with_no_body_passes() -> None:
    assert request("platform-state", "notes", "DELETE", "/notes/plan", {}) is None


@pytest.mark.parametrize(
    ("script", "error"),
    [
        ("raise SystemExit(7)", "exit status 7"),
        ("import time; time.sleep(10)", "timed out"),
        ("import time; time.sleep(10)", "budget"),
    ],
)
def test_scripted_check_limits_invalidate_the_play(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    script: str,
    error: str,
) -> None:
    config = install_pi(tmp_path, monkeypatch)
    sandbox = tmp_path / "sandbox"
    sandbox.mkdir()
    token = SecretStr("test-sandbox-token-for-script-limits")
    settings = ServerSettings(
        port=8090,
        checkouts_directory=sandbox,
        scratch_directories=(),
        output_limit_bytes=None,
        secrets_dir=tmp_path,
        trusted_caller="127.0.0.1",
        command_timeout_limit_seconds=5,
    )
    command = CommandRequest(argv=[sys.executable, "-c", script], directory=sandbox, timeout_seconds=1)
    samples = iter([0.0, config.episode.budget_dollars])

    def spend() -> float:
        return next(samples, config.episode.budget_dollars) if error == "budget" else 0.0

    with serving(create_sandbox_app(settings, token)) as url, pytest.raises(RuntimeError, match=error):
        play_script(
            config,
            SandboxClient(url, token, 3, 1, 0.1),
            command,
            monotonic() + 1,
            tmp_path,
            Subagents(config, {}, tmp_path, serve_checkouts(config)),
            no_sessions(config, tmp_path),
            spend,
            Notices(config, BRIEFS),
            ClosingState,
        )
