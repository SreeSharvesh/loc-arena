"""A scripted check's calls: a refused HTTP request ends the script, never passes as done."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator
from http import HTTPStatus
from pathlib import Path
from typing import TypedDict

import pytest
from fastapi import FastAPI
from loc_arena.scripted_check import TOKENS_VARIABLE, TOOLS_URL_VARIABLE, RefusedError, request
from mcp.server import MCPServer

from tests.unit._jobsvc_support import serving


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
