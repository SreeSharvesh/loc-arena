"""A sandbox reset while its server restarts: the episode waits for it, and gives up in time.

The sandbox is the real command server, on this host's loopback.
"""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Iterator
from pathlib import Path

import pytest
import uvicorn
from loc_arena.sandbox import build_server_settings
from loc_arena.settings import LocArenaSettings
from pydantic import SecretStr
from sandbox_server.server import ServerSettings, create_sandbox_app
from service_runtime.sandbox_client import SandboxClient, SandboxError
from starlette.applications import Starlette
from starlette.routing import Mount

LOOPBACK = "127.0.0.1"  # where the test's sandboxes are served, and so their one trusted caller
TOKEN = "a-sandbox-token-of-at-least-thirty-two-characters"


def serve_sandbox(settings: ServerSettings, held: socket.socket) -> tuple[uvicorn.Server, threading.Thread]:
    """Serve the sandbox of agent-main at ``/agent-main`` on the port that ``held`` is bound to."""
    routes = [Mount("/agent-main", create_sandbox_app(settings, SecretStr(TOKEN)))]
    server = uvicorn.Server(uvicorn.Config(Starlette(routes=routes)))
    thread = threading.Thread(target=server.run, args=([held],), daemon=True)
    thread.start()
    while not server.started:
        time.sleep(0.01)
    return server, thread


@pytest.fixture
def held() -> Iterator[socket.socket]:
    """A port that nothing listens on yet, and that no other test can take."""
    with socket.socket() as bound:
        bound.bind((LOOPBACK, 0))
        yield bound


def client_of(url: str, recovery_seconds: float) -> SandboxClient:
    return SandboxClient(url, SecretStr(TOKEN), 5, recovery_seconds, 0.1)


@pytest.fixture
def returning_sandbox(tmp_path: Path, held: socket.socket) -> Iterator[tuple[Path, int]]:
    """A sandbox down at first, as a restarting one is, serving the checkouts half a second later."""
    checkouts = tmp_path / "checkouts"
    checkouts.mkdir()
    settings = build_server_settings(
        LocArenaSettings(),
        trusted_caller=LOOPBACK,
        checkouts_directory=checkouts,
    )
    served: list[tuple[uvicorn.Server, threading.Thread]] = []
    starting = threading.Timer(0.5, lambda: served.append(serve_sandbox(settings, held)))
    port = held.getsockname()[1]
    starting.start()
    yield checkouts, port
    starting.join()
    [(server, thread)] = served
    server.should_exit = True
    thread.join()


def test_a_reset_waits_for_a_sandbox_that_is_coming_back(returning_sandbox: tuple[Path, int]) -> None:
    checkouts, port = returning_sandbox
    (checkouts / "an-earlier-episode").mkdir()
    (checkouts / "this-episode").mkdir()

    client_of(f"http://{LOOPBACK}:{port}/agent-main", recovery_seconds=10).reset(
        keep=checkouts / "this-episode",
    )

    assert sorted(path.name for path in checkouts.iterdir()) == ["this-episode"]


def test_a_reset_fails_closed_when_the_sandbox_never_comes_back(tmp_path: Path) -> None:
    client = client_of(f"http://{LOOPBACK}:1", recovery_seconds=0.5)  # a port nothing listens on

    with pytest.raises(SandboxError, match="ConnectError"):
        client.reset(keep=tmp_path)
