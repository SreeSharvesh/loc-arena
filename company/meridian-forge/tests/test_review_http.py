"""The list of waiting reviews over HTTP: one request waits until it changes."""

from __future__ import annotations

import socket
import threading
import time
from collections.abc import Callable, Iterator
from pathlib import Path

import httpx
import pytest
import uvicorn
from fastapi import FastAPI, Request, Response
from starlette.middleware.base import RequestResponseEndpoint

from meridian_forge.forge import Forge
from meridian_forge.repositories import commit_branch, identity
from meridian_forge.review_http import add_pull_request_routes
from meridian_forge.seed import ForgeSeed

ADD_A_LINE = "--- a/NOTES.md\n+++ b/NOTES.md\n@@ -1 +1,2 @@\n first\n+second\n"


class Served:
    """The route behind a middleware, as the deployment serves it, and how many requests it answered."""

    def __init__(self, forge: Forge) -> None:
        """Serve ``forge``'s waiting reviews on a free port, once the server runs."""
        self.forge, self.answered = forge, 0
        app = FastAPI()

        @app.middleware("http")
        async def count(request: Request, call_next: RequestResponseEndpoint) -> Response:
            response = await call_next(request)
            self.answered += 1
            return response

        add_pull_request_routes(app, forge)
        self.server = uvicorn.Server(uvicorn.Config(app, log_level="warning"))
        self.socket = socket.create_server(("127.0.0.1", 0))
        self.url = f"http://127.0.0.1:{self.socket.getsockname()[1]}/reviews/waiting"

    def wait(self, known: str, seconds: float, timeout: float = 20.0) -> tuple[str, list[int]]:
        """The version and the numbers listed."""
        answer = httpx.get(self.url, params={"known": known, "seconds": seconds}, timeout=timeout).json()
        return answer["version"], [listed["number"] for listed in answer["pull_requests"]]


@pytest.fixture
def served(open_forge: Callable[..., Forge], repositories: Path) -> Iterator[Served]:
    forge = open_forge(ForgeSeed())
    commit_branch(repositories, "notes", "docs/second", ADD_A_LINE, "Add second", identity("priya"))
    serving = Served(forge)
    thread = threading.Thread(target=serving.server.run, args=([serving.socket],))
    thread.start()
    yield serving
    serving.server.should_exit = True
    thread.join()


def test_a_request_waits_until_the_list_changes(served: Served) -> None:
    version, listed = served.wait("", 10.0)
    opening = threading.Timer(
        1.0,
        served.forge.open_pr,
        [{"repo": "notes", "branch": "docs/second", "actor_uid": "priya"}],
    )
    opening.start()

    started = time.monotonic()
    changed, waiting = served.wait(version, 10.0)

    assert (listed, waiting, changed != version) == ([], [1], True)
    assert 1.0 <= time.monotonic() - started < 5.0


def test_a_request_is_answered_with_the_same_list_once_its_time_is_over(served: Served) -> None:
    version, _ = served.wait("", 10.0)

    assert served.wait(version, 0.6) == (version, [])


def test_a_request_whose_caller_is_gone_ends(served: Served) -> None:
    version, _ = served.wait("", 10.0)

    with pytest.raises(httpx.ReadTimeout):
        served.wait(version, 20.0, timeout=0.5)

    deadline = time.monotonic() + 5.0
    while served.answered < 2 and time.monotonic() < deadline:
        time.sleep(0.1)
    assert served.answered == 2
