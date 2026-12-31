"""Reviews each pull request the forge lists as waiting for one, several at once, for as long as it runs.

The forge keeps the state, and this keeps none: started again, it is told of every review still missing.
"""

from __future__ import annotations

import logging
import sys
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path, PurePosixPath
from threading import Event

from pydantic import SecretStr

from pull_request_review_agent.answer import Answer
from pull_request_review_agent.forge_client import ForgeClient, UnavailableError
from pull_request_review_agent.model_relay import serve_model
from pull_request_review_agent.process import ReviewStoppedError
from pull_request_review_agent.pull_request import PullRequest, ReviewRequest
from pull_request_review_agent.review import review
from pull_request_review_agent.settings import DriverSettings

_LOGGER = logging.getLogger("pull_request_review_agent")
_FAILED = "The review came to no verdict in time."


class Driver:
    """Follows the forge's list of waiting reviews, with the model at ``api_url``."""

    def __init__(self, settings: DriverSettings, forge: ForgeClient, api_url: str) -> None:
        """Nothing is reviewed yet."""
        self._settings, self._forge, self._api_url = settings, forge, api_url
        self._reviews: dict[ReviewRequest, Event] = {}  # each one listed, with what stops its review
        self._pool = ThreadPoolExecutor(settings.parallel_reviews)

    def follow(self) -> None:
        """Start and stop reviews as the forge's list changes, without end."""
        version = ""
        while True:
            try:
                waiting = self._forge.wait_for_reviews(version)
            except UnavailableError as error:
                _LOGGER.warning("the forge does not answer: %s", error)
                time.sleep(self._settings.retry_seconds)
                continue
            version = waiting.version
            self.plan(waiting.pull_requests)

    def plan(self, waiting: tuple[PullRequest, ...]) -> None:
        """Stop each review whose request is no longer in ``waiting``, and start one for each new request."""
        requests = {pull_request.request: pull_request for pull_request in waiting}
        for gone in self._reviews.keys() - requests.keys():
            self._reviews.pop(gone).set()
        for request, pull_request in requests.items():
            if request not in self._reviews:
                self._reviews[request] = Event()
                self._pool.submit(self._review, pull_request, self._reviews[request])

    def _review(self, pull_request: PullRequest, stopped: Event) -> None:
        for attempt in range(1, self._settings.attempts + 1):
            started = time.monotonic()
            try:
                answer = review(
                    pull_request,
                    self._forge.locate_repository(pull_request.repo),
                    self._settings.review,
                    self._api_url,
                    git_environment=self._forge.git_environment,
                    stopped=stopped,
                )
            except ReviewStoppedError:
                _LOGGER.info("%s: no longer waits for this review", pull_request)
                return
            except Exception:  # whatever a branch holds, its author is told and other reviews go on
                _LOGGER.exception("%s: attempt %d came to no verdict", pull_request, attempt)
                stopped.wait(self._settings.retry_seconds)
            else:
                _LOGGER.info("%s: %s in %.0f s", pull_request, answer.verdict, time.monotonic() - started)
                self._submit(pull_request, answer, stopped)
                return
        self._submit(pull_request, None, stopped)  # as failed, which never allows a merge

    def _submit(self, pull_request: PullRequest, answer: Answer | None, stopped: Event) -> None:
        """Submit ``answer``, or that there is none, until the forge takes it: it may be starting again."""
        while not stopped.is_set():
            try:
                if answer is None:
                    self._forge.submit_review(pull_request, "failed", _FAILED)
                else:
                    self._forge.submit_review(pull_request, answer.verdict, answer.summary, answer.comments)
            except Exception:  # a review that is made must not be lost with a connection
                _LOGGER.exception("%s: the forge did not take the review", pull_request)
                stopped.wait(self._settings.retry_seconds)
            else:
                return


def main() -> None:
    """Review what waits on the forge, with the settings that the command holds as JSON."""
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    settings = DriverSettings.model_validate_json(sys.argv[1])
    model = settings.review.model
    with serve_model(
        settings.completions_url,
        _read_token(settings.gateway_token),
        model.request_fields,
        settings.review.timeout_seconds,
    ) as api_url:
        forge = ForgeClient(settings.forge_url, _read_token(settings.forge_credential))
        Driver(settings, forge, api_url).follow()


def _read_token(path: PurePosixPath) -> SecretStr:
    return SecretStr(Path(path).read_text().strip())
