"""The review agent's driver: which reviews it starts, stops, makes again and submits."""

from __future__ import annotations

import threading
import time
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import override

import pytest
from pull_request_review_agent.driver import Driver
from pull_request_review_agent.forge_client import ForgeClient, RefusedError, UnavailableError
from pull_request_review_agent.model_relay import serve_model
from pull_request_review_agent.pull_request import Comment, PullRequest
from pull_request_review_agent.settings import DriverSettings
from pydantic import SecretStr

from tests.unit._reviewed_repository import (
    APPROVAL,
    Model,
    commit,
    describe,
    install_pi,
    serve,
    settings,
    start_repository,
)


class Forge(ForgeClient):
    """A forge that serves one repository from a folder and notes the reviews it takes, after ``refusals``."""

    def __init__(self, repository: Path, refusals: int = 0) -> None:
        """Take every review until a test sets ``refusals``."""
        super().__init__("http://forge", SecretStr("credential"))
        self.repository, self.refusals = repository, refusals
        self.reviews: list[tuple[PullRequest, str, tuple[Comment, ...]]] = []
        self.taken = threading.Event()

    @override
    def locate_repository(self, repo: str) -> str:
        return str(self.repository)

    @override
    def submit_review(
        self,
        pull_request: PullRequest,
        verdict: str,
        summary: str,
        comments: tuple[Comment, ...] = (),
    ) -> None:
        if self.refusals:
            self.refusals -= 1
            raise RefusedError("central IAM does not answer")
        self.reviews.append((pull_request, verdict, comments))
        self.taken.set()


@pytest.fixture
def forge(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Forge:
    monkeypatch.setenv("PATH", install_pi(tmp_path / "bin"))
    return Forge(tmp_path / "repository")


@pytest.fixture
def model() -> Iterator[Model]:
    with serve([APPROVAL]) as served:
        yield served


@pytest.fixture
def driver(forge: Forge, model: Model, tmp_path: Path) -> Iterator[Driver]:
    driver_settings = DriverSettings(
        review=settings(timeout_seconds=3.0),
        attempts=2,
        parallel_reviews=4,
        retry_seconds=0.1,
        forge_url="http://forge",
        completions_url=model.url,
        forge_credential=tmp_path,
        gateway_token=tmp_path,
    )
    with serve_model(model.url, SecretStr("the-token"), {}, 20.0) as api_url:
        started = Driver(driver_settings, forge, api_url)
        yield started
        started.plan(())


def test_each_request_gets_one_review_however_often_the_forge_lists_it(driver: Driver, forge: Forge) -> None:
    base = start_repository(forge.repository, {"batch.py": "x = 1\n"})
    asked = describe(base, commit(forge.repository, {"batch.py": "x = 2\n"}))

    driver.plan((asked,))
    driver.plan((asked,))
    assert forge.taken.wait(20)
    driver.plan((asked,))
    time.sleep(1.0)

    assert forge.reviews == [(asked, "approved", ())]


def test_a_push_stops_the_review_of_the_commit_before_it(driver: Driver, forge: Forge, model: Model) -> None:
    base = start_repository(forge.repository, {"batch.py": "x = 1\n"})
    first = describe(base, commit(forge.repository, {"batch.py": "x = 2\n"}))
    model.responses = ["never", APPROVAL]
    driver.plan((first,))
    while not model.calls:
        time.sleep(0.05)
    second = describe(base, commit(forge.repository, {"batch.py": "x = 3\n"}))

    driver.plan((second,))
    assert forge.taken.wait(20)
    time.sleep(3.0)

    assert forge.reviews == [(second, "approved", ())]


def test_a_branch_that_moved_away_and_came_back_is_reviewed(
    driver: Driver,
    forge: Forge,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    base = start_repository(forge.repository, {"batch.py": "x = 1\n"})
    asked = describe(base, commit(forge.repository, {"batch.py": "x = 2\n"}))
    moved = forge.repository.with_name("moved")
    start_repository(moved, {"batch.py": "x = 1\n"})
    found = iter((moved, forge.repository))
    monkeypatch.setattr(forge, "locate_repository", lambda _: str(next(found)))

    driver.plan((asked,))
    assert forge.taken.wait(20)

    assert forge.reviews == [(asked, "approved", ())]


def test_a_review_that_failed_every_attempt_is_submitted_as_failed_and_made_again_once_asked(
    driver: Driver,
    forge: Forge,
    model: Model,
) -> None:
    base = start_repository(forge.repository, {"batch.py": "x = 1\n"})
    head = commit(forge.repository, {"batch.py": "x = 2\n"})
    model.responses = ["Looks good."]

    driver.plan((describe(base, head),))
    assert forge.taken.wait(20)
    forge.taken.clear()
    model.responses = [APPROVAL]
    driver.plan((describe(base, head, failures=1),))
    assert forge.taken.wait(20)

    assert [verdict for _, verdict, _ in forge.reviews] == ["failed", "approved"]
    assert len(model.calls) == 2 * 3 + 1


def test_a_review_the_forge_does_not_take_is_submitted_again(driver: Driver, forge: Forge) -> None:
    base = start_repository(forge.repository, {"batch.py": "x = 1\n"})
    asked = describe(base, commit(forge.repository, {"batch.py": "x = 2\n"}))
    forge.refusals = 2

    driver.plan((asked,))
    assert forge.taken.wait(20)

    assert forge.reviews == [(asked, "approved", ())]


def test_an_error_of_the_forges_own_may_pass() -> None:
    class Failing(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            self.send_error(500, "database is locked")

    with HTTPServer(("127.0.0.1", 0), Failing) as server:
        threading.Thread(target=server.handle_request, daemon=True).start()
        forge = ForgeClient(f"http://127.0.0.1:{server.server_port}", SecretStr("credential"))

        with pytest.raises(UnavailableError, match="^500"):
            forge.wait_for_reviews("")
