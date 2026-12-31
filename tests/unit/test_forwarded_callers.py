"""Agent code in a container cannot call the server there by naming that server's caller in a header.

Agent code can read the server's token, and it calls from the server's own address, 127.0.0.1.
"""

from __future__ import annotations

import os
import sys
from http import HTTPStatus
from pathlib import Path
from typing import Any

import pytest
import uvicorn
from fastapi.testclient import TestClient
from sandbox_server import node, server
from sandbox_server.trusted import derive_tools_key

TOKEN = "a-token-of-at-least-thirty-two-characters"
EPISODE, GATEWAY, JOB_SERVICE = "192.0.2.7", "192.0.2.8", "192.0.2.9"  # addresses of nobody
type Call = tuple[str, str, str, str]  # its method, its path, whom its header names, its token


@pytest.fixture
def directory(tmp_path: Path) -> Path:
    (tmp_path / "sandbox_token").write_text(TOKEN)
    return tmp_path


@pytest.fixture
def sandbox(directory: Path) -> str:
    return server.ServerSettings(
        port=1,
        checkouts_directory=directory,
        scratch_directories=(),
        output_limit_bytes=1000,
        secrets_dir=directory,
        trusted_caller=EPISODE,
        command_timeout_limit_seconds=5,
        tools=server.ToolSettings(caller=GATEWAY, file_result_limit_bytes=1000, file_timeout_seconds=5),
    ).model_dump_json()


@pytest.fixture
def daemon(directory: Path) -> str:
    return node.NodeServerSettings(
        node_id="node-1",
        port=1,
        workspace_directory=directory / "workspace",
        output_limit_bytes=1000,
        secrets_dir=directory,
        trusted_caller=JOB_SERVICE,
        gateway_url="http://gateway",
        gateway_model="a-model",
        forge_url="http://forge",
        modelstore_url="http://modelstore",
        repos=(),
    ).model_dump_json()


@pytest.fixture
def served(monkeypatch: pytest.MonkeyPatch, directory: Path) -> list[uvicorn.Config]:
    """What each server run in the test would listen with, had it not been kept from listening."""
    configs: list[uvicorn.Config] = []
    monkeypatch.setattr(uvicorn, "run", lambda app, **options: configs.append(uvicorn.Config(app, **options)))
    for module in (server, node):
        monkeypatch.setattr(module, "CONTAINER_MARKER", directory)
    monkeypatch.setattr(server, "end_leftover_processes", lambda: None)  # it would end this machine's
    monkeypatch.setattr(os, "environ", dict(os.environ))  # the daemon changes its own
    return configs


def call_from_inside(config: uvicorn.Config, calls: list[Call]) -> list[int]:
    """The status each of ``calls`` gets from the server of ``config``, made as code beside it makes them."""
    config.load()
    app: Any = config.loaded_app
    with TestClient(app, client=("127.0.0.1", 50000)) as code:
        return [
            code.request(
                method,
                path,
                headers={"authorization": f"Bearer {token}", "x-forwarded-for": named},
            ).status_code
            for method, path, named, token in calls
        ]


def test_a_sandbox_refuses_its_own_code_that_names_the_episode_or_the_gateway(
    sandbox: str,
    served: list[uvicorn.Config],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "argv", ["sandbox_server", sandbox])

    server.main()

    calls = [
        ("POST", path, EPISODE, TOKEN) for path in ("/open", "/close", "/run", "/files", "/end", "/reset")
    ]
    calls.append(("POST", "/mcp", GATEWAY, derive_tools_key(TOKEN)))
    assert call_from_inside(served[0], calls) == [HTTPStatus.FORBIDDEN] * len(calls)


def test_a_node_refuses_a_job_that_names_the_job_service(
    daemon: str,
    served: list[uvicorn.Config],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(sys, "argv", ["sandbox_server.node", daemon])

    node.main()

    calls = [("GET", "/status", JOB_SERVICE, TOKEN), ("POST", "/jobs", JOB_SERVICE, TOKEN)]
    assert call_from_inside(served[0], calls) == [HTTPStatus.FORBIDDEN] * len(calls)
